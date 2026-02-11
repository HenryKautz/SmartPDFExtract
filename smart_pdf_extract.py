#!/usr/bin/env python3
"""
smart_pdf_extract.py - Intelligent PDF text extraction

Extracts embedded text from PDFs with heuristics to:
  - Flow multi-column prose into single continuous paragraphs
  - Detect and preserve table structures with column alignment
  - Handle headers, footers, and page numbers

Usage:
    python smart_pdf_extract.py input.pdf                    # → input.txt
    python smart_pdf_extract.py input.pdf -o output.txt      # → output.txt
    python smart_pdf_extract.py docs/                        # all PDFs in docs/ recursively
    python smart_pdf_extract.py a.pdf b.pdf -o outdir/       # → outdir/a.txt, outdir/b.txt
    python smart_pdf_extract.py input.pdf -v                 # verbose/debug mode

Requirements:
    pip install pdfplumber

Author: Claude (for Henry's AI Agents course)
"""

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pdfplumber


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class TextBlock:
    """A rectangular region of text on a page."""
    x0: float
    y0: float  # top
    x1: float
    y1: float  # bottom
    text: str
    block_type: str = "prose"  # "prose", "table", "header", "footer"

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def height(self):
        return self.y1 - self.y0

    @property
    def midx(self):
        return (self.x0 + self.x1) / 2

    @property
    def midy(self):
        return (self.y0 + self.y1) / 2


@dataclass
class TableRegion:
    """Bounding box of a detected table."""
    x0: float
    y0: float
    x1: float
    y1: float
    table_obj: object = None  # pdfplumber table object
    formatted: str = ""


# ---------------------------------------------------------------------------
# Table formatting
# ---------------------------------------------------------------------------

def format_table(table_data: list[list]) -> str:
    """Format a table as aligned plain-text columns."""
    if not table_data:
        return ""

    # Clean cells
    cleaned = []
    for row in table_data:
        cleaned.append([
            (cell or "").replace("\n", " ").strip() for cell in row
        ])

    # Compute column widths
    n_cols = max(len(r) for r in cleaned)
    col_widths = [0] * n_cols
    for row in cleaned:
        for i, cell in enumerate(row):
            if i < n_cols:
                col_widths[i] = max(col_widths[i], len(cell))

    # Build formatted rows
    lines = []
    for row_idx, row in enumerate(cleaned):
        parts = []
        for i in range(n_cols):
            cell = row[i] if i < len(row) else ""
            parts.append(cell.ljust(col_widths[i]))
        line = "  |  ".join(parts)
        lines.append(line)

        # Add separator after header row
        if row_idx == 0:
            sep_parts = ["-" * w for w in col_widths]
            lines.append("--+--".join(sep_parts))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Heuristics for detecting structure
# ---------------------------------------------------------------------------

def is_header_footer(word_objs: list[dict], page_height: float,
                     margin_frac: float = 0.06) -> tuple[list, list, list]:
    """
    Split words into header, footer, and body based on vertical position.
    Returns (header_words, body_words, footer_words).
    """
    top_margin = page_height * margin_frac
    bottom_margin = page_height * (1 - margin_frac)

    header, body, footer = [], [], []
    for w in word_objs:
        if w["top"] < top_margin:
            header.append(w)
        elif w["top"] > bottom_margin:
            footer.append(w)
        else:
            body.append(w)
    return header, body, footer


def detect_columns(words: list[dict], page_width: float,
                   min_gap_frac: float = 0.04,
                   min_lines_frac: float = 0.25) -> list[tuple[float, float]]:
    """
    Detect column boundaries using per-line gap voting.

    Instead of requiring a continuous vertical gap across all words,
    this finds gaps that appear consistently across many lines.  This
    handles full-width headings or other elements that span columns.

    Returns list of (x_start, x_end) column extents.
    """
    if not words:
        return []

    line_groups = group_words_into_lines(words)
    if not line_groups:
        return []

    min_gap = page_width * min_gap_frac
    n_lines = len(line_groups)

    # For each line, find large internal gaps and record their edges
    gap_edges: list[tuple[float, float]] = []
    for line in line_groups:
        for i in range(len(line) - 1):
            left_edge = line[i]["x1"]
            right_edge = line[i + 1]["x0"]
            if right_edge - left_edge > min_gap:
                gap_edges.append((left_edge, right_edge))

    page_x0 = min(w["x0"] for w in words)
    page_x1 = max(w["x1"] for w in words)

    if not gap_edges:
        return [(page_x0, page_x1)]

    # Cluster gap edges by midpoint proximity
    cluster_tol = page_width * 0.05
    gap_edges.sort(key=lambda g: (g[0] + g[1]) / 2)

    clusters: list[list[tuple[float, float]]] = [[gap_edges[0]]]
    for edge in gap_edges[1:]:
        mid = (edge[0] + edge[1]) / 2
        prev_mid = (clusters[-1][-1][0] + clusters[-1][-1][1]) / 2
        if mid - prev_mid < cluster_tol:
            clusters[-1].append(edge)
        else:
            clusters.append([edge])

    # Keep clusters present on enough lines to be a real column boundary
    min_votes = max(3, int(n_lines * min_lines_frac))
    significant_gaps: list[tuple[float, float]] = []
    for cluster in clusters:
        if len(cluster) >= min_votes:
            avg_left = sum(e[0] for e in cluster) / len(cluster)
            avg_right = sum(e[1] for e in cluster) / len(cluster)
            significant_gaps.append((avg_left, avg_right))

    if not significant_gaps:
        return [(page_x0, page_x1)]

    # Build column extents from the gap boundaries
    significant_gaps.sort()
    columns: list[tuple[float, float]] = []
    col_start = page_x0
    for gap_left, gap_right in significant_gaps:
        columns.append((col_start, gap_left))
        col_start = gap_right
    columns.append((col_start, page_x1))

    # Filter out columns too narrow to be prose (likely table cells, not columns)
    min_col_width = page_width * 0.2
    columns = [c for c in columns if c[1] - c[0] >= min_col_width]

    return columns if len(columns) > 1 else [(page_x0, page_x1)]


def words_in_region(words: list[dict], x0: float, y0: float,
                    x1: float, y1: float, tolerance: float = 2.0) -> list[dict]:
    """Filter words that fall within a bounding box."""
    return [
        w for w in words
        if w["x0"] >= x0 - tolerance and w["x1"] <= x1 + tolerance
        and w["top"] >= y0 - tolerance and w["bottom"] <= y1 + tolerance
    ]


def words_outside_regions(words: list[dict],
                          regions: list[TableRegion],
                          tolerance: float = 2.0) -> list[dict]:
    """Return words not inside any of the given regions."""
    result = []
    for w in words:
        inside = False
        for r in regions:
            if (w["x0"] >= r.x0 - tolerance and w["x1"] <= r.x1 + tolerance
                    and w["top"] >= r.y0 - tolerance
                    and w["bottom"] <= r.y1 + tolerance):
                inside = True
                break
        if not inside:
            result.append(w)
    return result


def group_words_into_lines(words: list[dict],
                           line_tolerance: float = 3.0) -> list[list[dict]]:
    """
    Group words into lines by vertical position, sort left-to-right.
    Returns list of lines, each line a list of word dicts.
    """
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (w["top"], w["x0"]))

    lines: list[list[dict]] = []
    current_line = [sorted_words[0]]

    for w in sorted_words[1:]:
        if abs(w["top"] - current_line[-1]["top"]) <= line_tolerance:
            current_line.append(w)
        else:
            current_line.sort(key=lambda w2: w2["x0"])
            lines.append(current_line)
            current_line = [w]

    if current_line:
        current_line.sort(key=lambda w2: w2["x0"])
        lines.append(current_line)

    return lines


def join_line_words(word_list: list[dict]) -> str:
    """
    Join words in a line with gap-aware spacing.
    Avoids inserting spaces between fragments of the same word that were
    split by pdfplumber due to character-level positioning in the PDF.
    """
    if not word_list:
        return ""
    if len(word_list) == 1:
        return word_list[0]["text"]

    # Compute gaps between consecutive words
    gaps = [word_list[i + 1]["x0"] - word_list[i]["x1"]
            for i in range(len(word_list) - 1)]

    # Default threshold: fraction of average font size
    avg_size = sum(w.get("size", 12) for w in word_list) / len(word_list)
    threshold = avg_size * 0.25

    # Try to find a natural split in the gap distribution (bimodal detection).
    # If gaps cluster into two groups (intra-word vs inter-word), use the
    # boundary between clusters as the threshold.
    if len(gaps) >= 2:
        sorted_gaps = sorted(gaps)
        best_ratio = 1.0
        best_idx = -1
        for i in range(len(sorted_gaps) - 1):
            if sorted_gaps[i] > 0.5:
                ratio = sorted_gaps[i + 1] / sorted_gaps[i]
            else:
                ratio = float("inf") if sorted_gaps[i + 1] > 0.5 else 1.0
            if ratio > best_ratio:
                best_ratio = ratio
                best_idx = i
        # If there's a clear jump (>50% increase), use that as the boundary
        if best_ratio > 1.5 and best_idx >= 0:
            threshold = (sorted_gaps[best_idx] + sorted_gaps[best_idx + 1]) / 2

    parts = [word_list[0]["text"]]
    for i, gap in enumerate(gaps):
        if gap >= threshold:
            parts.append(" ")
        parts.append(word_list[i + 1]["text"])
    return "".join(parts)


def reassemble_lines(words: list[dict], line_tolerance: float = 3.0) -> list[str]:
    """
    Group words into lines by vertical position, then join with gap-aware spacing.
    Returns list of text lines.
    """
    line_groups = group_words_into_lines(words, line_tolerance)
    return [join_line_words(line) for line in line_groups]


def has_tabular_gaps(line: list[dict]) -> bool:
    """Check if a line has gaps consistent with tabular layout (column boundaries)."""
    if len(line) < 2:
        return False
    avg_size = sum(w.get("size", 12) for w in line) / len(line)
    return any(
        line[i + 1]["x0"] - line[i]["x1"] > avg_size
        for i in range(len(line) - 1)
    )


def detect_tabular_content(line_groups: list[list[dict]]) -> bool:
    """Detect if line groups form a tabular layout based on large internal gaps."""
    if len(line_groups) < 3:
        return False
    tabular_count = sum(1 for line in line_groups if has_tabular_gaps(line))
    return tabular_count / len(line_groups) > 0.4


def format_tabular_lines(line_groups: list[list[dict]]) -> str:
    """Format tabular content, preserving each line as a separate row."""
    return "\n".join(join_line_words(line) for line in line_groups)


def flow_column_text(words: list[dict], columns: list[tuple[float, float]],
                     line_tolerance: float = 3.0) -> str:
    """
    For multi-column layouts, read each column top-to-bottom, left-to-right.
    Detects tabular content and preserves line breaks; otherwise flows paragraphs.
    """
    if not words or not columns:
        return ""

    all_line_groups: list[list[dict]] = []
    for col_x0, col_x1 in columns:
        col_words = [
            w for w in words
            if w["x0"] >= col_x0 - 5 and w["x1"] <= col_x1 + 5
        ]
        line_groups = group_words_into_lines(col_words, line_tolerance)
        all_line_groups.extend(line_groups)

    if detect_tabular_content(all_line_groups):
        return format_tabular_lines(all_line_groups)

    lines = [join_line_words(lg) for lg in all_line_groups]
    return join_paragraphs(lines)


def join_paragraphs(lines: list[str]) -> str:
    """
    Merge lines into paragraphs using heuristics:
    - Blank lines → paragraph break
    - Lines ending without sentence-ending punctuation → continue paragraph
    - Short lines followed by indented/capitalized lines → paragraph break
    - Lines that look like headings (short, capitalized) → separate
    """
    if not lines:
        return ""

    paragraphs = []
    current = []

    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue

        # Heuristic: is this a heading?
        is_heading = (
            len(stripped) < 80
            and not stripped.endswith(",")
            and (stripped.isupper() or stripped.istitle())
            and not any(stripped.endswith(c) for c in [".", ":", ";", ","])
            and len(stripped.split()) <= 10
        )

        # Heuristic: paragraph break indicators
        prev_line = current[-1] if current else ""
        starts_new_paragraph = (
            is_heading
            or (prev_line and prev_line.rstrip().endswith((".", "!", "?", ":")))
            and stripped[0].isupper()
            and len(stripped) > 20
        )

        if starts_new_paragraph and current:
            paragraphs.append(" ".join(current))
            current = []

        # Hyphenated line breaks: rejoin
        if current and current[-1].endswith("-"):
            current[-1] = current[-1][:-1] + stripped
        else:
            current.append(stripped)

    if current:
        paragraphs.append(" ".join(current))

    return "\n\n".join(paragraphs)


# ---------------------------------------------------------------------------
# Main extraction logic
# ---------------------------------------------------------------------------

def extract_page(page, verbose: bool = False) -> str:
    """Extract text from a single page with smart column/table handling."""
    page_width = page.width
    page_height = page.height

    # --- Step 1: Detect tables ---
    tables = page.find_tables()
    table_regions = []
    for t in tables:
        bbox = t.bbox  # (x0, y0, x1, y1)
        data = t.extract()
        tr = TableRegion(
            x0=bbox[0], y0=bbox[1], x1=bbox[2], y1=bbox[3],
            table_obj=t,
            formatted=format_table(data)
        )
        table_regions.append(tr)

    if verbose:
        print(f"  [DEBUG] Found {len(table_regions)} table(s)", file=sys.stderr)

    # --- Step 2: Get all words ---
    all_words = page.extract_words(
        x_tolerance=3, y_tolerance=3,
        keep_blank_chars=True,
        extra_attrs=["fontname", "size"]
    )

    if not all_words:
        return ""

    # --- Step 3: Separate header/footer ---
    header_words, body_words, footer_words = is_header_footer(
        all_words, page_height
    )

    if verbose:
        print(f"  [DEBUG] Words: {len(all_words)} total, "
              f"{len(header_words)} header, {len(body_words)} body, "
              f"{len(footer_words)} footer", file=sys.stderr)

    # --- Step 4: Remove words inside table regions ---
    prose_words = words_outside_regions(body_words, table_regions)

    if verbose:
        print(f"  [DEBUG] Prose words (outside tables): {len(prose_words)}",
              file=sys.stderr)

    # --- Step 5: Detect columns in prose regions ---
    columns = detect_columns(prose_words, page_width)

    if verbose:
        print(f"  [DEBUG] Detected {len(columns)} column(s): "
              f"{[(round(c[0],1), round(c[1],1)) for c in columns]}",
              file=sys.stderr)

    # --- Step 6: Build ordered output ---
    # We need to interleave prose and tables in reading order (top to bottom).
    # Create output segments with y-position for sorting.

    segments = []  # (y_position, text)

    # Process prose by vertical bands between/around tables
    if len(columns) > 1:
        # Multi-column: flow text column-by-column
        prose_text = flow_column_text(prose_words, columns)
        if prose_text.strip():
            # Use median y position of prose words for ordering
            y_pos = sorted(w["top"] for w in prose_words)[len(prose_words) // 2] if prose_words else 0
            segments.append((y_pos, prose_text))
    else:
        # Single column: check for tabular content vs prose
        line_groups = group_words_into_lines(prose_words)
        if detect_tabular_content(line_groups):
            prose_text = format_tabular_lines(line_groups)
        else:
            lines = [join_line_words(lg) for lg in line_groups]
            prose_text = join_paragraphs(lines)
        if prose_text.strip():
            y_pos = sorted(w["top"] for w in prose_words)[len(prose_words) // 2] if prose_words else 0
            segments.append((y_pos, prose_text))

    # Add tables
    for tr in table_regions:
        if tr.formatted.strip():
            segments.append((tr.y0, f"\n{tr.formatted}\n"))

    # Sort by vertical position
    segments.sort(key=lambda s: s[0])

    # Combine
    output_parts = [seg[1] for seg in segments]
    return "\n\n".join(output_parts)


def extract_pdf(pdf_path: str, verbose: bool = False) -> str:
    """Extract text from entire PDF with smart handling."""
    all_pages = []

    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages):
            if verbose:
                print(f"[DEBUG] Processing page {i + 1}/{len(pdf.pages)}",
                      file=sys.stderr)

            page_text = extract_page(page, verbose=verbose)
            if page_text.strip():
                all_pages.append(f"--- Page {i + 1} ---\n\n{page_text}")

    return "\n\n".join(all_pages)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def collect_pdfs(inputs: list[str]) -> list[Path]:
    """Resolve input paths to a sorted list of PDF files.

    Each input may be a .pdf file or a directory (searched recursively).
    """
    pdf_files: list[Path] = []
    for raw in inputs:
        p = Path(raw)
        if p.is_file():
            if p.suffix.lower() == ".pdf":
                pdf_files.append(p)
            else:
                print(f"[WARN] Skipping non-PDF file: {p}", file=sys.stderr)
        elif p.is_dir():
            pdf_files.extend(sorted(p.rglob("*.pdf")))
        else:
            print(f"[WARN] Not a file or directory: {p}", file=sys.stderr)
    return sorted(set(pdf_files))


def main():
    parser = argparse.ArgumentParser(
        description="Smart PDF text extraction: flows multi-column prose, "
                    "preserves tables."
    )
    parser.add_argument("inputs", nargs="+",
                        help="Input PDF file(s) and/or directories (recursive)")
    parser.add_argument("-o", "--output",
                        help="Output file (single input) or directory (multiple inputs)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Print debug info to stderr")
    parser.add_argument("--no-page-markers", action="store_true",
                        help="Omit '--- Page N ---' markers")

    args = parser.parse_args()

    pdf_files = collect_pdfs(args.inputs)
    if not pdf_files:
        print("No PDF files found.", file=sys.stderr)
        sys.exit(1)

    for pdf_path in pdf_files:
        # Determine output path
        if args.output:
            if len(pdf_files) == 1 and not os.path.isdir(args.output):
                out_path = Path(args.output)
            else:
                out_dir = Path(args.output)
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / pdf_path.with_suffix(".txt").name
        else:
            out_path = pdf_path.with_suffix(".txt")

        result = extract_pdf(str(pdf_path), verbose=args.verbose)

        if args.no_page_markers:
            result = re.sub(r"--- Page \d+ ---\n\n", "", result)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(result, encoding="utf-8")
        print(f"{pdf_path} -> {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()

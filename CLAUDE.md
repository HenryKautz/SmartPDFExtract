# CLAUDE.md - Project Context for SmartPDFExtract

## Project Overview
SmartPDFExtract is a Python CLI tool for intelligent PDF text extraction. It was developed for Henry Kautz's AI Agents course. The tool handles multi-column layouts, table detection, and paragraph flowing — challenges that naive PDF text extraction gets wrong.

## Architecture
- **Single-file tool**: All logic lives in `smart_pdf_extract.py`
- **Library dependency**: `pdfplumber` for PDF parsing (word extraction, table detection)
- **No external ML models**: All heuristics are rule-based (gap analysis, position thresholds, etc.)

## Key Design Decisions
- Column detection uses per-line gap voting rather than requiring continuous vertical whitespace, so full-width headings don't break column detection
- Word joining uses bimodal gap analysis to distinguish intra-word splits (caused by PDF character positioning) from true inter-word spaces
- Tables are detected both by pdfplumber's ruled-line finder and by a secondary heuristic that looks for consistent large internal gaps across lines
- Header/footer detection uses a fixed 6% page margin threshold

## Data Flow
1. `extract_pdf()` iterates pages
2. `extract_page()` orchestrates per-page processing:
   - `page.find_tables()` → `TableRegion` objects with formatted text
   - `page.extract_words()` → word dicts with position/font metadata
   - `is_header_footer()` → separates header/body/footer words
   - `words_outside_regions()` → prose words (not in tables)
   - `detect_columns()` → column boundary detection
   - `flow_column_text()` or `join_paragraphs()` → final text assembly
3. Output segments (prose + tables) are sorted by vertical position and joined

## Testing
- Test PDFs are in `pdf_embedded/` (Congressional Record PDFs with multi-column layouts)
- Output directories `smarttext/` and `smarttext2/` contain extraction results for comparison
- Run with `-v` flag for debug output showing column detection details

## Common Development Tasks
- To test changes: `python smart_pdf_extract.py test.pdf -v`
- To batch process: `python smart_pdf_extract.py pdf_embedded/ -o smarttext2/`
- Compare outputs: `diff smarttext/ smarttext2/`

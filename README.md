# SmartPDFExtract

Intelligent PDF text extraction that flows multi-column prose into continuous paragraphs and preserves table structures with column alignment.

## Features

- **Multi-column detection**: Automatically detects multi-column layouts and flows text in reading order (top-to-bottom within each column, left-to-right across columns)
- **Table preservation**: Detects tables (both ruled and implied by spacing) and formats them as aligned plain-text columns
- **Header/footer removal**: Strips page headers, footers, and page numbers
- **Paragraph flowing**: Merges broken lines into coherent paragraphs, rejoining hyphenated words
- **Batch processing**: Process single files, multiple files, or entire directories recursively

## Requirements

- Python 3.10+
- [pdfplumber](https://github.com/jsvine/pdfplumber)

## Installation

```bash
pip install pdfplumber
```

## Usage

```bash
# Extract a single PDF (output goes to input.txt alongside the PDF)
python smart_pdf_extract.py input.pdf

# Specify output file
python smart_pdf_extract.py input.pdf -o output.txt

# Process all PDFs in a directory recursively
python smart_pdf_extract.py docs/

# Multiple files to an output directory
python smart_pdf_extract.py a.pdf b.pdf -o outdir/

# Verbose/debug mode (prints column detection info to stderr)
python smart_pdf_extract.py input.pdf -v

# Omit page markers from output
python smart_pdf_extract.py input.pdf --no-page-markers
```

## How It Works

1. **Table detection** -- uses pdfplumber's built-in table finder to locate ruled tables and extract their data
2. **Word extraction** -- pulls individual words with position and font metadata
3. **Header/footer separation** -- words in the top/bottom 6% of the page are classified as headers/footers and excluded
4. **Column detection** -- analyzes per-line gaps across the page; gaps that recur across many lines indicate column boundaries
5. **Tabular vs. prose classification** -- lines with large internal gaps are treated as tabular data and kept line-by-line; otherwise lines are flowed into paragraphs
6. **Paragraph assembly** -- consecutive lines are merged, with heuristics for headings, sentence boundaries, and hyphenation

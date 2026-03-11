# CQ Paper Fetcher

This project uses a real Chromium browser to:

1. Open `https://scholar.google.com/`
2. Search for a scientific query
3. Parse the first page of Scholar results
4. Open the target article pages
5. Extract basic metadata and article text into a JSON file

## Install

```bash
python3 -m pip install --target .vendor -r requirements.txt
PYTHONPATH=.vendor PLAYWRIGHT_BROWSERS_PATH=.playwright python3 -m playwright install chromium
```

If you prefer a virtual environment, that also works, but your system needs the `python3-venv` package first.
If `python3 -m pip` is unavailable, install your system's `python3-pip` package first.

## Run

Visible browser mode is the default, because Google Scholar may show consent or verification pages.

```bash
python scholar_browser_fetcher.py "graph neural networks drug discovery" --max-results 8 --fetch-top 3
```

Headless mode:

```bash
python scholar_browser_fetcher.py "graph neural networks drug discovery" --headless
```

Output is written to `outputs/<timestamp>_<query>.json`.

## Output shape

Each JSON file contains:

- `results`: Scholar result cards from the first page
- `articles`: content extracted from the first few result links you chose to open

## Notes

- This implementation uses browser automation, not direct HTTP scraping.
- Google Scholar may require manual verification. When that happens, the script pauses and lets you solve it in the opened browser window.
- Some result links go to PDFs or paywalled pages. For direct PDF targets, the script records the URL and a note instead of extracting full text.
- Page structures vary heavily across publishers, so article extraction is heuristic rather than guaranteed.

## Example

```bash
python scholar_browser_fetcher.py "large language models science" --max-results 5 --fetch-top 2
```

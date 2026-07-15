# ZipRecruiter Job Scraper

Scrapes ZipRecruiter job listings using BeautifulSoup with Cloudflare WAF bypass.

Includes three scraping strategies (tried in order):
1. **JobsPipe API** — hosted job aggregation API (30+ sources including ZipRecruiter). Requires `JOBSPIPE_API_KEY` (`jp_live_...`). Bypasses all scraping/WAF issues. **Recommended.**
2. **Direct scraping with TLS impersonation** — uses `curl_cffi` to impersonate Chrome 131, with session cookies and realistic headers. Works from residential IPs; datacenter IPs get Cloudflare-challenged.
3. **JobSpy fallback** — open-source scraper (`python-jobspy`), scrapes Indeed/LinkedIn/Glassdoor/Google as fallback when ZipRecruiter blocks.

## Setup

```bash
pip install -r requirements.txt
```

Set your JobsPipe API key (recommended):
```bash
export JOBSPIPE_API_KEY="jp_live_..."
```

## Usage

Search all 4 default job categories:
```bash
python scrape_jobs.py
```

Search custom terms:
```bash
python scrape_jobs.py --search "health data scientist" "clinical AI" --location "United States" --limit 50
```

Output formats: JSON (default), CSV
```bash
python scrape_jobs.py --format csv --output jobs.csv
```

## Job Searches

Default searches (tailored for DPT + AI/data science + sports biomechanics background):
- Health Data Scientist
- AI Clinical / Computer Vision
- Sports Analyst / Scientist
- AI Clinical Data Scientist

Edit `SEARCHES` in `scrape_jobs.py` to customize.

## Output

- `jobs.json` — full results with title, company, location, URL, salary, description, source
- `jobs.csv` — same data, CSV format

## Notes

- **ZipRecruiter blocks datacenter IPs with Cloudflare WAF** — run from a residential IP, or use the JobsPipe API (recommended)
- JobsPipe aggregates 30+ job boards including ZipRecruiter, LinkedIn, Indeed, Y Combinator, and company career pages
- Rate limiting is built in (1s delay between requests for direct scraping)
- Respects robots.txt

## License

MIT

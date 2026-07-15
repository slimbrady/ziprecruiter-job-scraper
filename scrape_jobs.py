#!/usr/bin/env python3
"""
ZipRecruiter Job Scraper
========================

Scrapes job listings from ZipRecruiter + fallback sources.

Strategies (tried in order):
1. JobsPipe API (recommended) — aggregates 30+ job boards including ZipRecruiter
   Set JOBSPIPE_API_KEY env var (jp_live_...)
2. Direct ZipRecruiter scraping with TLS impersonation (curl_cffi + BeautifulSoup)
   Works from residential IPs, gets Cloudflare-blocked from datacenter IPs
3. JobSpy fallback — scrapes Indeed/Google/LinkedIn

Usage:
    python scrape_jobs.py
    python scrape_jobs.py --search "health data scientist" "clinical AI" --limit 50
    python scrape_jobs.py --format csv --output jobs.csv
"""

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from typing import List, Optional
from urllib.parse import urlencode, quote_plus

# ============================================================================
# Config
# ============================================================================

DEFAULT_SEARCHES = [
    "health data scientist",
    "AI clinical computer vision",
    "sports analyst",
    "AI clinical data scientist",
]

DEFAULT_LOCATION = "United States"
DEFAULT_LIMIT = 30

# ============================================================================
# Data model
# ============================================================================

@dataclass
class Job:
    title: str
    company: str
    location: str
    url: str
    description: str = ""
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    salary_currency: str = "USD"
    date_posted: str = ""
    source: str = ""
    search_term: str = ""

    def to_dict(self):
        return asdict(self)


# ============================================================================
# Strategy 1: JobsPipe API (RECOMMENDED)
# ============================================================================

def scrape_jobspipe(search_terms: List[str], location: str = "United States",
                    limit: int = 30, api_key: Optional[str] = None) -> List[Job]:
    """Search via JobsPipe API — aggregates 30+ job boards including ZipRecruiter."""
    api_key = api_key or os.getenv("JOBSPIPE_API_KEY")
    if not api_key:
        return []

    try:
        from jobspipe import Jobspipe
    except ImportError:
        print("  jobspipe not installed, skipping JobsPipe API", file=sys.stderr)
        return []

    print(f"  [JobsPipe] Searching {len(search_terms)} term(s)...", file=sys.stderr)
    client = Jobspipe(api_key=api_key)
    all_jobs = []

    for term in search_terms:
        try:
            results = client.jobs.search(
                description_or=[term],
                job_country_code_or=["US"],
                limit=limit,
                include_total_results=True,
            )
            print(f"    '{term}' → {results.metadata.total_results} total, "
                  f"got {len(results.data)} jobs", file=sys.stderr)
            for j in results.data:
                # Try to detect if this came from ZipRecruiter
                url = getattr(j, 'url', '') or ''
                source = getattr(j, 'source_name', '') or getattr(j, 'job_board', '') or 'jobspipe'
                is_zr = 'ziprecruiter' in url.lower() or 'ziprecruiter' in str(source).lower()
                
                all_jobs.append(Job(
                    title=j.job_title,
                    company=j.company or '',
                    location=f"{getattr(j, 'location_city', '')}, "
                             f"{getattr(j, 'location_region_code', '')}".strip(', '),
                    url=url,
                    description=getattr(j, 'description', '')[:2000],
                    salary_min=getattr(j, 'salary_min', None),
                    salary_max=getattr(j, 'salary_max', None),
                    salary_currency=getattr(j, 'salary_currency', 'USD') or 'USD',
                    date_posted=str(getattr(j, 'posted_at', '')),
                    source=f"jobspipe/{source}{ ' [ZR]' if is_zr else ''}",
                    search_term=term,
                ))
        except Exception as e:
            print(f"    JobsPipe error for '{term}': {e}", file=sys.stderr)
            continue

    # De-dupe by URL
    seen = set()
    unique = []
    for job in all_jobs:
        if job.url not in seen:
            seen.add(job.url)
            unique.append(job)
    
    zr_count = sum(1 for j in unique if 'ziprecruiter' in j.source.lower() or 'ziprecruiter' in j.url.lower())
    print(f"  [JobsPipe] {len(unique)} unique jobs ({zr_count} from ZipRecruiter)",
          file=sys.stderr)
    return unique


# ============================================================================
# Strategy 2: Direct ZipRecruiter scraping (BeautifulSoup + TLS impersonation)
# ============================================================================

def scrape_ziprecruiter_direct(search_terms: List[str], location: str = "United States",
                               limit: int = 30) -> List[Job]:
    """Scrape ZipRecruiter directly with TLS impersonation + BeautifulSoup.
    
    NOTE: ZipRecruiter uses Cloudflare Bot Management which blocks datacenter IPs
    even with proper TLS fingerprinting. This works best from residential IPs.
    If blocked, use the JobsPipe API instead (Strategy 1).
    """
    try:
        from curl_cffi import requests
        from bs4 import BeautifulSoup
    except ImportError:
        print("  curl_cffi / beautifulsoup4 not installed, skipping direct ZR scrape",
              file=sys.stderr)
        return []

    print(f"  [ZipRecruiter Direct] Searching {len(search_terms)} term(s)...",
          file=sys.stderr)
    
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                      'AppleWebKit/537.36 (KHTML, like Gecko) '
                      'Chrome/131.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,'
                  'image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Upgrade-Insecure-Requests': '1',
    })

    all_jobs = []

    # Warm up: hit homepage first to get Cloudflare cookies
    try:
        print("    Warming up session (homepage)...", file=sys.stderr)
        r = session.get('https://www.ziprecruiter.com/',
                        impersonate='chrome131', timeout=15)
        if r.status_code != 200:
            print(f"    Homepage blocked: {r.status_code}", file=sys.stderr)
            return []
        time.sleep(1.5)
    except Exception as e:
        print(f"    Warmup failed: {e}", file=sys.stderr)
        return []

    for term in search_terms:
        print(f"    Searching ZipRecruiter: '{term}'...", file=sys.stderr)
        try:
            # ZipRecruiter search URL
            params = {'search': term, 'location': location}
            url = f"https://www.ziprecruiter.com/jobs-search?{urlencode(params)}"
            
            r = session.get(url, impersonate='chrome131', timeout=15)
            
            if r.status_code == 403 or 'Just a moment' in r.text or 'cloudflare' in r.text.lower():
                print(f"      Blocked by Cloudflare WAF — try JobsPipe API or run from residential IP",
                      file=sys.stderr)
                break

            if r.status_code != 200:
                print(f"      HTTP {r.status_code}", file=sys.stderr)
                continue

            soup = BeautifulSoup(r.text, 'lxml')
            jobs_found = 0

            # ZipRecruiter job cards — try multiple selectors (they change frequently)
            selectors = [
                'article.job_result',
                'div.job_result',
                'div[data-testid="job-card"]',
                'article[class*="job"]',
                'div[class*="jobResult"]',
            ]
            
            job_cards = []
            for sel in selectors:
                job_cards = soup.select(sel)
                if job_cards:
                    break
            
            # Fallback: look for job links
            if not job_cards:
                job_cards = soup.find_all('a', href=re.compile(r'/jobs/[^/]+/\d+'))
            
            print(f"      Found {len(job_cards)} job cards", file=sys.stderr)

            for card in job_cards[:limit]:
                try:
                    # Extract job data — try multiple patterns
                    if card.name == 'a':
                        # Card is the link itself
                        link = card
                        title_el = card
                        container = card.find_parent(['article', 'div'])
                    else:
                        link = card.find('a', href=re.compile(r'/jobs/|ziprecruiter\.com'))
                        title_el = card.find(['h2', 'h3', 'a'])
                        container = card

                    if not link:
                        continue

                    job_url = link.get('href', '')
                    if job_url.startswith('/'):
                        job_url = 'https://www.ziprecruiter.com' + job_url
                    if 'ziprecruiter.com' not in job_url:
                        continue

                    title = ''
                    if title_el:
                        title = title_el.get_text(strip=True)
                    
                    # Company name
                    company = ''
                    for sel in ['[data-testid="company-name"]', '.company_name',
                               '[class*="company"]', 'span[class*="employer"]']:
                        el = container.find_previous() if container else None
                        el = (container.select_one(sel) if container else None)
                        if el:
                            company = el.get_text(strip=True)
                            break

                    # Location
                    location_text = location
                    for sel in ['[data-testid="job-location"]', '.location',
                               '[class*="location"]']:
                        el = container.select_one(sel) if container else None
                        if el:
                            location_text = el.get_text(strip=True)
                            break

                    # Salary
                    salary_min = salary_max = None
                    salary_text = ''
                    for sel in ['[class*="salary"]', '[data-testid="salary"]']:
                        el = container.select_one(sel) if container else None
                        if el:
                            salary_text = el.get_text()
                            break
                    
                    if salary_text:
                        # Extract $XX,XXX - $YY,YYY
                        m = re.search(r'\$\s*([\d,]+)\s*(?:-|to|–)\s*\$\s*([\d,]+)', salary_text)
                        if m:
                            salary_min = float(m.group(1).replace(',', ''))
                            salary_max = float(m.group(2).replace(',', ''))

                    if title and job_url:
                        all_jobs.append(Job(
                            title=title,
                            company=company,
                            location=location_text,
                            url=job_url,
                            description='',
                            salary_min=salary_min,
                            salary_max=salary_max,
                            date_posted='',
                            source='ziprecruiter/direct',
                            search_term=term,
                        ))
                        jobs_found += 1

                except Exception:
                    continue

            print(f"      Extracted {jobs_found} jobs", file=sys.stderr)
            time.sleep(1.5)  # Rate limit — be nice

        except Exception as e:
            print(f"      Error searching '{term}': {e}", file=sys.stderr)
            continue

    # De-dupe
    seen = set()
    unique = []
    for job in all_jobs:
        if job.url not in seen:
            seen.add(job.url)
            unique.append(job)

    print(f"  [ZipRecruiter Direct] {len(unique)} unique jobs", file=sys.stderr)
    return unique


# ============================================================================
# Strategy 3: JobSpy fallback (Indeed / LinkedIn / Glassdoor / Google)
# ============================================================================

def scrape_jobspy_fallback(search_terms: List[str], location: str = "United States",
                           limit: int = 30) -> List[Job]:
    """Fallback: scrape Indeed/LinkedIn/etc via jobspy."""
    try:
        from jobspy import scrape_jobs as jobspy_scrape
    except ImportError:
        print("  python-jobspy not installed, skipping fallback", file=sys.stderr)
        return []

    print(f"  [JobSpy Fallback] Searching {len(search_terms)} term(s) on Indeed/Google...",
          file=sys.stderr)
    
    all_jobs = []
    for term in search_terms:
        try:
            jobs_df = jobspy_scrape(
                site_name=['indeed', 'google'],
                search_term=term,
                location=location,
                results_wanted=limit,
                country_indeed='USA',
                hours_old=720,
            )
            print(f"    '{term}' → {len(jobs_df)} jobs", file=sys.stderr)
            
            for _, row in jobs_df.iterrows():
                all_jobs.append(Job(
                    title=row.get('title', ''),
                    company=row.get('company', ''),
                    location=row.get('location', ''),
                    url=row.get('job_url', ''),
                    description=str(row.get('description', ''))[:2000],
                    date_posted=str(row.get('date_posted', '')),
                    source=str(row.get('site', 'jobspy')),
                    search_term=term,
                ))
        except Exception as e:
            print(f"    JobSpy error for '{term}': {e}", file=sys.stderr)
            continue

    # De-dupe
    seen = set()
    unique = []
    for job in all_jobs:
        if job.url and job.url not in seen:
            seen.add(job.url)
            unique.append(job)

    print(f"  [JobSpy Fallback] {len(unique)} unique jobs", file=sys.stderr)
    return unique


# ============================================================================
# Main orchestration
# ============================================================================

def search_all(search_terms: List[str], location: str = "United States",
               limit: int = 30, jobspipe_api_key: Optional[str] = None) -> List[Job]:
    """Try all strategies in order, combine results, de-dupe."""
    all_jobs = []

    # Strategy 1: JobsPipe API (best — includes ZipRecruiter + 30 other sources)
    jobs = scrape_jobspipe(search_terms, location, limit, jobspipe_api_key)
    all_jobs.extend(jobs)

    # Strategy 2: Direct ZipRecruiter scraping
    # Only try if JobsPipe didn't return ZipRecruiter results
    zr_count = sum(1 for j in all_jobs if 'ziprecruiter' in j.source.lower() or 'ziprecruiter' in j.url.lower())
    if zr_count == 0:
        jobs = scrape_ziprecruiter_direct(search_terms, location, limit)
        all_jobs.extend(jobs)

    # Strategy 3: JobSpy fallback (Indeed/Google)
    # Only if we still have < 5 results
    if len(all_jobs) < 5:
        jobs = scrape_jobspy_fallback(search_terms, location, limit)
        all_jobs.extend(jobs)

    # Final de-dupe across all sources
    seen = set()
    unique = []
    for job in all_jobs:
        key = job.url.lower() if job.url else f"{job.title}|{job.company}"
        if key not in seen:
            seen.add(key)
            unique.append(job)

    return unique


# ============================================================================
# CLI
# ============================================================================

def main():
    parser = argparse.ArgumentParser(
        description='Scrape job listings from ZipRecruiter (+ fallbacks)')
    parser.add_argument('--search', nargs='+',
                        default=DEFAULT_SEARCHES,
                        help='Search terms (default: health data scientist, '
                             'AI clinical computer vision, sports analyst, '
                             'AI clinical data scientist)')
    parser.add_argument('--location', default=DEFAULT_LOCATION,
                        help=f'Location filter (default: {DEFAULT_LOCATION})')
    parser.add_argument('--limit', type=int, default=DEFAULT_LIMIT,
                        help=f'Max results per search term (default: {DEFAULT_LIMIT})')
    parser.add_argument('--output', '-o', default='jobs.json',
                        help='Output file (default: jobs.json)')
    parser.add_argument('--format', choices=['json', 'csv'], default='json',
                        help='Output format (default: json)')
    parser.add_argument('--jobspipe-key',
                        default=os.getenv('JOBSPIPE_API_KEY'),
                        help='JobsPipe API key (or set JOBSPIPE_API_KEY env var)')
    parser.add_argument('--no-fallback', action='store_true',
                        help='Skip JobSpy fallback (ZipRecruiter/JobsPipe only)')
    
    args = parser.parse_args()

    print(f"Searching for: {', '.join(args.search)}", file=sys.stderr)
    print(f"Location: {args.location}", file=sys.stderr)
    print(file=sys.stderr)

    if args.jobspipe_key:
        jobs = search_all(args.search, args.location, args.limit,
                         jobspipe_api_key=args.jobspipe_key)
    else:
        # No JobsPipe key — try direct ZR + JobSpy fallback
        jobs = []
        zr_jobs = scrape_ziprecruiter_direct(args.search, args.location, args.limit)
        jobs.extend(zr_jobs)
        if not args.no_fallback and len(jobs) < 5:
            fallback = scrape_jobspy_fallback(args.search, args.location, args.limit)
            # De-dupe
            seen = {j.url.lower() for j in jobs if j.url}
            for job in fallback:
                if job.url.lower() not in seen:
                    jobs.append(job)
                    seen.add(job.url.lower())

    print(f"\n{'='*60}", file=sys.stderr)
    print(f"Total: {len(jobs)} unique jobs", file=sys.stderr)
    zr_jobs = [j for j in jobs if 'ziprecruiter' in j.source.lower() or 'ziprecruiter' in j.url.lower()]
    print(f"ZipRecruiter-originated: {len(zr_jobs)}", file=sys.stderr)
    print(f"{'='*60}\n", file=sys.stderr)

    # Output
    if args.format == 'json':
        with open(args.output, 'w') as f:
            json.dump([j.to_dict() for j in jobs], f, indent=2)
    else:  # csv
        import csv
        with open(args.output, 'w', newline='', encoding='utf-8') as f:
            if jobs:
                writer = csv.DictWriter(f, fieldnames=list(jobs[0].to_dict().keys()))
                writer.writeheader()
                for job in jobs:
                    writer.writerow(job.to_dict())

    print(f"Saved {len(jobs)} jobs to {args.output}")

    # Quick summary to stdout
    for job in jobs[:20]:
        src = f" [{job.source}]" if job.source else ""
        print(f"{job.title} @ {job.company} — {job.location}{src}")
        print(f"  {job.url}\n")


if __name__ == '__main__':
    main()

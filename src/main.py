import asyncio
import re
from typing import Any
from urllib.parse import urlparse
import httpx
from apify import Actor

SIGNATURES: dict[str, dict[str, list[str]]] = {
    "adPixels": {
        "Meta Pixel": [r"connect\.facebook\.net/[^\"']*/fbevents\.js", r"\bfbq\s*\(\s*['\"]init['\"]"],
        "Google Ads": [r"googleadservices\.com/pagead/conversion", r"googlesyndication\.com", r"['\"]AW-\d{6,}['\"]"],
        "TikTok Pixel": [r"analytics\.tiktok\.com/i18n/pixel", r"\bttq\.load\s*\("],
        "LinkedIn Insight Tag": [r"snap\.licdn\.com/li\.lms-analytics/insight\.min\.js", r"_linkedin_partner_id"],
        "Pinterest Tag": [r"s\.pinimg\.com/ct/core\.js", r"\bpintrk\s*\(\s*['\"]load['\"]"],
        "Snapchat Pixel": [r"sc-static\.net/scevent\.min\.js", r"\bsnaptr\s*\(\s*['\"]init['\"]"],
        "X (Twitter) Pixel": [r"static\.ads-twitter\.com/uwt\.js", r"\btwq\s*\(\s*['\"]init['\"]"],
        "Reddit Pixel": [r"redditstatic\.com/ads/pixel\.js", r"\brdt\s*\(\s*['\"]init['\"]"],
        "Microsoft UET": [r"bat\.bing\.com/bat\.js", r"uetq"],
    },
    "analytics": {
        "Google Tag Manager": [r"googletagmanager\.com/gtm\.js", r"\bGTM-[A-Z0-9]{5,}"],
        "Google Analytics 4": [r"googletagmanager\.com/gtag/js", r"['\"]G-[A-Z0-9]{6,}['\"]"],
        "Hotjar": [r"static\.hotjar\.com/c/hotjar-", r"_hjSettings"],
        "Microsoft Clarity": [r"clarity\.ms/tag/"],
        "Segment": [r"cdn\.segment\.com/analytics\.js"],
        "Mixpanel": [r"cdn\.mxpnl\.com/libs/mixpanel", r"api-js\.mixpanel\.com"],
        "Amplitude": [r"cdn\.amplitude\.com/libs/amplitude", r"api2\.amplitude\.com"],
        "PostHog": [r"posthog\.com/static/array\.js", r"posthog\.init\s*\("],
        "FullStory": [r"edge\.fullstory\.com/s/fs\.js", r"fullstory\.com/s/fs\.js"],
        "Heap": [r"cdn\.heapanalytics\.com/js/heap-"],
    },
    "cmsEcommerce": {
        "Shopify": [r"cdn\.shopify\.com", r"Shopify\.theme", r"x-shopify-stage"],
        "WordPress": [r"/wp-content/", r"/wp-includes/", r"name=['\"]generator['\"][^>]*WordPress"],
        "WooCommerce": [r"woocommerce", r"/plugins/woocommerce/"],
        "Webflow": [r"assets\.website-files\.com", r"cdn\.prod\.website-files\.com", r"data-wf-site"],
        "Wix": [r"static\.wixstatic\.com", r"X-Wix-Request-Id"],
        "Squarespace": [r"static1\.squarespace\.com", r"Squarespace"],
        "Magento": [r"Mage\.Cookies", r"/static/version\d+/frontend/"],
        "Next.js": [r"/_next/static/", r"__NEXT_DATA__"],
        "Nuxt.js": [r"/_nuxt/", r"__NUXT__"],
        "Ghost": [r"name=['\"]generator['\"][^>]*Ghost"],
    },
    "crmMarketing": {
        "HubSpot": [r"js\.hs-scripts\.com", r"js\.hsforms\.net", r"js\.hs-analytics\.net"],
        "Klaviyo": [r"static\.klaviyo\.com/onsite/js/klaviyo\.js", r"a\.klaviyo\.com"],
        "Intercom": [r"widget\.intercom\.io", r"intercomSettings"],
        "Zendesk": [r"static\.zdassets\.com", r"ekr\.zdassets\.com"],
        "Drift": [r"js\.driftt\.com"],
        "Crisp": [r"client\.crisp\.chat/l\.js"],
        "Mailchimp": [r"chimpstatic\.com/mcjs-connected", r"list-manage\.com/subscribe"],
        "Gorgias": [r"config\.gorgias\.chat", r"bundle\.gorgias\.chat"],
        "Salesforce Pardot": [r"pi\.pardot\.com/pd\.js"],
        "ActiveCampaign": [r"diffuser-cdn\.app-us1\.com"],
    },
    "cdnHosting": {
        "Cloudflare": [r"cf-ray:", r"server:\s*cloudflare"],
        "Vercel": [r"x-vercel-id:", r"server:\s*vercel"],
        "Netlify": [r"x-nf-request-id:", r"server:\s*netlify"],
        "AWS CloudFront": [r"x-amz-cf-id:", r"cloudfront"],
        "Fastly": [r"x-served-by:\s*cache-", r"via:[^\n]*fastly"],
        "Akamai": [r"akamai", r"x-akamai-"],
    },
}


def normalize_url(raw_url: str) -> str:
    text = raw_url.strip()
    if not text:
        return ""
    if not text.startswith(("http://", "https://")):
        text = f"https://{text}"
    return text


def extract_title(html_text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1)).strip()[:200]


def detect_technologies(html_text: str, headers_blob: str) -> dict[str, list[str]]:
    combined_body = html_text[:400000]
    combined_all = f"{headers_blob}\n{combined_body}"
    results: dict[str, list[str]] = {}

    for category, tools in SIGNATURES.items():
        found: list[str] = []
        target_text = headers_blob if category == "cdnHosting" else combined_all
        for tool_name, patterns in tools.items():
            for pattern in patterns:
                if re.search(pattern, target_text, re.IGNORECASE):
                    found.append(tool_name)
                    break
        results[category] = found

    return results


async def scan_website(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    raw_url: str,
) -> dict[str, Any]:
    url = normalize_url(raw_url)
    parsed = urlparse(url)
    domain = parsed.netloc.lower().removeprefix("www.")

    async with semaphore:
        try:
            resp = await client.get(url)
            headers_blob = "\n".join(f"{k.lower()}: {v}" for k, v in resp.headers.items())
            html_text = resp.text or ""
            detected = detect_technologies(html_text, headers_blob)

            gtm_ids = sorted(set(re.findall(r"\bGTM-[A-Z0-9]{5,10}\b", html_text)))[:5]
            ga4_ids = sorted(set(re.findall(r"\bG-[A-Z0-9]{6,12}\b", html_text)))[:5]
            all_tech = (
                detected["adPixels"]
                + detected["analytics"]
                + detected["cmsEcommerce"]
                + detected["crmMarketing"]
                + detected["cdnHosting"]
            )

            return {
                "inputUrl": raw_url,
                "finalUrl": str(resp.url),
                "domain": domain,
                "statusCode": resp.status_code,
                "pageTitle": extract_title(html_text),
                "hasAdPixels": len(detected["adPixels"]) > 0,
                "adPixelCount": len(detected["adPixels"]),
                "adPixels": ", ".join(detected["adPixels"]),
                "analytics": ", ".join(detected["analytics"]),
                "cmsEcommerce": ", ".join(detected["cmsEcommerce"]),
                "crmMarketing": ", ".join(detected["crmMarketing"]),
                "cdnHosting": ", ".join(detected["cdnHosting"]),
                "gtmIds": gtm_ids,
                "ga4Ids": ga4_ids,
                "allTechnologies": all_tech,
                "totalDetected": len(all_tech),
                "error": "",
            }
        except Exception as exc:
            Actor.log.warning(f"Failed to scan {url}: {exc}")
            return {
                "inputUrl": raw_url,
                "finalUrl": url,
                "domain": domain,
                "statusCode": None,
                "pageTitle": "",
                "hasAdPixels": False,
                "adPixelCount": 0,
                "adPixels": "",
                "analytics": "",
                "cmsEcommerce": "",
                "crmMarketing": "",
                "cdnHosting": "",
                "gtmIds": [],
                "ga4Ids": [],
                "allTechnologies": [],
                "totalDetected": 0,
                "error": str(exc)[:300],
            }


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}

        raw_urls = actor_input.get("urls")
        if not isinstance(raw_urls, list) or not raw_urls:
            raw_urls = [
                "https://www.shopify.com",
                "https://www.hubspot.com",
                "https://www.stripe.com",
                "https://www.webflow.com",
                "https://www.figma.com",
            ]

        clean_urls: list[str] = []
        seen: set[str] = set()
        for entry in raw_urls:
            normalized = normalize_url(str(entry))
            if normalized and normalized not in seen:
                seen.add(normalized)
                clean_urls.append(normalized)

        if not clean_urls:
            raise ValueError("Please provide at least one valid website URL or domain.")

        only_with_ad_pixels = bool(actor_input.get("onlyWithAdPixels", False))
        max_concurrency = max(1, min(int(actor_input.get("maxConcurrency") or 5), 20))
        timeout_seconds = max(5, min(int(actor_input.get("timeoutSeconds") or 20), 60))

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        semaphore = asyncio.Semaphore(max_concurrency)

        async with httpx.AsyncClient(
            timeout=float(timeout_seconds),
            follow_redirects=True,
            headers=headers,
        ) as client:
            tasks = [scan_website(client, semaphore, u) for u in clean_urls]
            scanned = await asyncio.gather(*tasks)

        final_records = [
            rec for rec in scanned
            if not only_with_ad_pixels or rec["hasAdPixels"]
        ]

        chunk_size = 100
        for i in range(0, len(final_records), chunk_size):
            await Actor.push_data(final_records[i : i + chunk_size])

        Actor.log.info(
            f"Scan complete: checked {len(clean_urls)} websites, exported {len(final_records)} records."
        )

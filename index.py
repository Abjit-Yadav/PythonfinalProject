import time
import csv
import os
import json
import random
import re
from datetime import datetime
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager


# ============================================================
# CONFIG
# ============================================================
keyword       = "Computer Science"
START_PAGE    = 101
MAX_PAGES     = 335

PROGRESS_FILE = "classcentral_progress.json"   # detail pages already scraped
LINKS_FILE    = "classcentral_links.json"       # all collected PLP cards
PAGE_FILE     = "classcentral_page.json"        # last completed PLP page number
CSV_FILE      = f"classcentral_courses_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
scrape_time   = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

CSV_HEADERS = [
    "Keyword", "Scrape Time", "Course Name", "Image", "Course Link",
    "Bio", "Duration (hrs)", "Platform", "Rating", "Review Count",
    "Level", "Instructor", "Certification Type", "Skills", "Shareable"
]


# ============================================================
# PROGRESS / CRASH RECOVERY
# ============================================================
def load_progress():
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()

def save_progress(done_links: set):
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(list(done_links), f)

def load_collected_links():
    if os.path.exists(LINKS_FILE):
        with open(LINKS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_collected_links(cards: list):
    with open(LINKS_FILE, "w", encoding="utf-8") as f:
        json.dump(cards, f, ensure_ascii=False, indent=2)

def load_last_page():
    """Return the last successfully completed PLP page number, or START_PAGE-1 if none."""
    if os.path.exists(PAGE_FILE):
        with open(PAGE_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("last_completed_page", START_PAGE - 1)
    return START_PAGE - 1

def save_last_page(page_num: int):
    with open(PAGE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_completed_page": page_num}, f)

def append_rows_to_csv(rows: list):
    file_exists = os.path.exists(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(CSV_HEADERS)
        writer.writerows(rows)


# ============================================================
# DURATION NORMALISATION
# ============================================================
def normalize_duration(duration_text):
    duration_text = duration_text.lower()
    numbers = list(map(int, re.findall(r'\d+', duration_text)))
    if not numbers:
        return "Duration not available"
    value = sum(numbers) / len(numbers)
    if "hour" in duration_text or "hr" in duration_text:
        return value
    elif "day" in duration_text:
        return value * 8
    elif "week" in duration_text:
        return value * 40
    elif "month" in duration_text:
        return value * 160
    return "Duration not available"


# ============================================================
# URL HELPERS
# ============================================================
def build_search_url(page_num: int) -> str:
    return (
        f"https://www.classcentral.com/search"
        f"?q={keyword.replace(' ', '+')}&page={page_num}"
    )

def normalize_course_url(url: str) -> str:
    """Convert /classroom/ URLs → /course/ for proper detail page scraping."""
    if "/classroom/" in url:
        url = url.replace("/classroom/", "/course/")
    return url


# ============================================================
# DRIVER SETUP
# ============================================================
def make_driver():
    options = Options()
    # options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    drv = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()), options=options
    )
    drv.execute_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    return drv


# ============================================================
# HELPERS
# ============================================================
def close_popup(driver):
    try:
        popup = driver.find_element(By.XPATH, "//div[@id='signup-slidein']")
        if popup.is_displayed():
            close_btn = driver.find_element(
                By.XPATH, "//div[@id='signup-slidein']//button"
            )
            close_btn.click()
            time.sleep(0.5)
    except Exception:
        pass

def is_cloudflare_page(driver):
    try:
        title = driver.title.lower()
        src   = driver.page_source.lower()
        return (
            "just a moment" in title
            or "checking your browser" in title
            or "challenge-platform" in src
            or "cf-browser-verification" in src
            or "cf_clearance" in src
        )
    except Exception:
        return False

def safe_get(driver, url) -> bool:
    try:
        driver.get(url)
        time.sleep(random.uniform(1.5, 2.5))
        if is_cloudflare_page(driver):
            print(f"  [CF] Cloudflare hit — skipping: {url}")
            return False
        return True
    except Exception as e:
        print(f"  [NAV] Error navigating to {url}: {e}")
        return False


# ============================================================
# PHASE 1 — Collect PLP cards by navigating each page URL
# ============================================================
def collect_all_cards(driver):
    """
    Instead of clicking 'Load More' (which bloats the DOM), we navigate
    directly to each paginated URL:

        /search?q=...&page=1   → scrape ~15 cards  → save checkpoint
        /search?q=...&page=2   → scrape ~15 cards  → save checkpoint
        ...
        /search?q=...&page=300 → scrape ~15 cards  → save checkpoint

    Benefits:
      • DOM stays light — only ~15 cards per load, no accumulation
      • Every page is a natural checkpoint — crash-safe at page granularity
      • On restart: reads classcentral_page.json, jumps to last_page+1, continues

    Crash resume example (target 1–300):
      Run 1 → breaks at page 36  → restarts from page 37
      Run 2 → breaks at page 170 → restarts from page 171
      Run 3 → breaks at page 230 → restarts from page 231
      Run 4 → completes pages 231–300
    """
    all_cards  = load_collected_links()
    seen_links = {card["link"] for card in all_cards}
    last_done  = load_last_page()
    resume_from = last_done + 1 if last_done >= START_PAGE else START_PAGE

    if resume_from > MAX_PAGES:
        print(f"[PHASE 1] All pages ({START_PAGE}–{MAX_PAGES}) already done. Skipping.")
        return all_cards

    if last_done >= START_PAGE:
        print(f"[PHASE 1] Resuming from page {resume_from} "
              f"(have {len(all_cards)} cards, last done: page {last_done})")
    else:
        print(f"[PHASE 1] Starting fresh — pages {START_PAGE} to {MAX_PAGES}")

    # ── Page loop ────────────────────────────────────────────────────────
    for page_num in range(resume_from, MAX_PAGES + 1):
        url = build_search_url(page_num)
        print(f"\n[PHASE 1] Page {page_num}/{MAX_PAGES} → {url}")

        ok = safe_get(driver, url)
        if not ok:
            print(f"  [SKIP] Could not load page {page_num} — saving and stopping.")
            # Save whatever we have; next restart continues from this page
            save_last_page(page_num - 1)
            save_collected_links(all_cards)
            break

        time.sleep(1)
        close_popup(driver)

        # ── Harvest cards on this page ───────────────────────────────────
        try:
            cards_on_page = driver.find_elements(
                By.XPATH, "//li[contains(@class,'course-list-course')]"
            )
        except Exception as e:
            print(f"  [ERR] Could not find cards on page {page_num}: {e}")
            save_last_page(page_num - 1)
            save_collected_links(all_cards)
            break

        new_cards = []
        for card in cards_on_page:
            try:
                link = card.find_element(
                    By.XPATH, ".//a[contains(@class,'course-name')]"
                ).get_attribute("href")
            except Exception:
                link = "NA"

            if link in seen_links:
                continue
            seen_links.add(link)

            try:
                name = card.find_element(
                    By.XPATH, ".//h2[@itemprop='name']"
                ).text
            except Exception:
                name = "NA"

            try:
                image = card.find_element(
                    By.XPATH, ".//a[contains(@class,'ratio')]//img"
                ).get_attribute("src")
            except Exception:
                image = "NA"

            try:
                bio = card.find_element(
                    By.XPATH, ".//p[contains(@class,'text-2')]"
                ).text
            except Exception:
                bio = "NA"

            new_cards.append({"name": name, "image": image, "link": link, "bio": bio})

        all_cards.extend(new_cards)

        # ── Checkpoint after every page ──────────────────────────────────
        save_last_page(page_num)
        save_collected_links(all_cards)

        print(f"  +{len(new_cards)} new cards  (total: {len(all_cards)})")

        # If a page returns 0 cards, we've gone past the last result page
        if len(new_cards) == 0 and len(cards_on_page) == 0:
            print(f"  [END] No cards found on page {page_num} — reached end of results.")
            break

        # Polite delay between page loads
        time.sleep(random.uniform(1.5, 2.5))

    print(f"\n[PHASE 1] Complete — {len(all_cards)} unique cards collected.")
    return all_cards


# ============================================================
# PHASE 2 — Visit each detail page and scrape extra fields
# ============================================================
def scrape_detail_page(driver, link):
    link = normalize_course_url(link)   # /classroom/ → /course/

    defaults = {
        "duration":           "Duration not available",
        "platform":           "NA",
        "rating":             "0",
        "reviews":            "0",
        "level":              "NA",
        "instructor":         "NA",
        "certification_type": "NA",
        "skills":             "NA",
        "shareable":          "NA",
    }

    ok = safe_get(driver, link)
    if not ok:
        print(f"  [SKIP] Could not load detail page: {link}")
        return defaults

    # Duration
    try:
        duration_elements = driver.find_elements(
            By.XPATH,
            "//span[contains(text(),'week') or contains(text(),'hour') "
            "or contains(text(),'hr') or contains(text(),'day') "
            "or contains(text(),'month')]"
        )
        duration = "Duration not available"
        for el in duration_elements:
            text = el.text.strip().lower()
            if any(w in text for w in ['week', 'hour', 'hr', 'day', 'month']):
                duration = normalize_duration(text)
                break
    except Exception:
        duration = "Duration not available"

    # Platform
    try:
        platform = driver.find_element(
            By.XPATH,
            "//a[contains(@data-overlay-trigger,'\"type\": \"provider\"')]"
        ).text.strip()
    except Exception:
        platform = "NA"

    # Rating
    try:
        rating = driver.find_element(
            By.XPATH,
            "(//p[contains(@class,'text-1') or contains(@class,'text-2')]"
            "//strong[contains(text(),'.')])[1]"
        ).text.strip()
    except Exception:
        rating = "0"

    # Reviews
    try:
        reviews = driver.find_element(
            By.XPATH,
            "(//p[contains(@class,'text-2')]//strong[3] "
            "| //p[contains(@class,'text-1')]//strong[2])"
        ).text.strip()
    except Exception:
        reviews = "0"

    # Level
    try:
        level = driver.find_element(
            By.XPATH,
            "//li[.//i[contains(@class,'icon-level')]]"
            "//span[contains(@class,'line-tight')]"
        ).text.strip()
    except Exception:
        level = "NA"

    # Instructor
    try:
        instructor = driver.find_element(
            By.XPATH,
            "//h3[contains(text(),'Taught by')]/following-sibling::p"
        ).text.strip()
    except Exception:
        instructor = "NA"

    # Certification Type
    try:
        certification_type = driver.find_element(
            By.XPATH,
            "//span[@class='text-2 line-tight' and contains(text(),'Certificate')]"
        ).text.strip()
    except Exception:
        certification_type = "NA"

    # Skills
    try:
        skills = driver.find_element(
            By.XPATH,
            "//div[contains(@class,'truncatable-area')]"
        ).text.strip()
    except Exception:
        skills = "NA"

    # Shareable
    try:
        driver.find_element(
            By.XPATH, "//i[contains(@class,'icon-share-charcoal')]"
        )
        shareable = "Yes"
    except Exception:
        shareable = "NA"

    return {
        "duration":           duration,
        "platform":           platform,
        "rating":             rating,
        "reviews":            reviews,
        "level":              level,
        "instructor":         instructor,
        "certification_type": certification_type,
        "skills":             skills,
        "shareable":          shareable,
    }


# ============================================================
# MAIN
# ============================================================
def main():
    done_links = load_progress()
    print(f"[RESUME] {len(done_links)} detail pages already scraped.")

    driver = make_driver()

    # ── PHASE 1: Navigate each page URL, harvest ~15 cards per page ───────
    collected_cards = collect_all_cards(driver)
    save_collected_links(collected_cards)

    # ── PHASE 2: Visit each detail page ───────────────────────────────────
    print(f"\n[PHASE 2] Scraping detail pages for {len(collected_cards)} cards …")
    scraped_count = 0

    for idx, card in enumerate(collected_cards, start=1):
        link = card["link"]

        if link in done_links:
            print(f"  [SKIP-DUP] ({idx}/{len(collected_cards)}) {link}")
            continue

        print(f"  [{idx}/{len(collected_cards)}] {link}")
        detail = scrape_detail_page(driver, link)

        row = [
            keyword,
            scrape_time,
            card["name"],
            card["image"],
            link,                          # original PLP link in CSV
            card["bio"],
            detail["duration"],
            detail["platform"],
            detail["rating"],
            detail["reviews"],
            detail["level"],
            detail["instructor"],
            detail["certification_type"],
            detail["skills"],
            detail["shareable"],
        ]

        append_rows_to_csv([row])
        done_links.add(link)
        save_progress(done_links)
        scraped_count += 1

        time.sleep(random.uniform(1, 2))

    print(f"\n✅ Done! Scraped {scraped_count} courses this session.")
    print(f"   CSV      → {CSV_FILE}")
    print(f"   Progress → {PROGRESS_FILE}")
    driver.quit()


if __name__ == "__main__":
    main()
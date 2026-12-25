import asyncio
import io
import os
import re
import sys
import traceback
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import NamedTuple
from urllib.parse import unquote, urlparse

import discord
import requests
import urllib3
from dotenv import load_dotenv
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from webdriver_manager.chrome import ChromeDriverManager

HOME_URL = 'https://www.math.nsysu.edu.tw/~problem/'
TAIWAN_TZ = timezone(timedelta(hours=8))

# GitHub may start the scheduled run many hours late, so the run of a given day can happen
# before that day's announcement is published, or not happen at all. Looking back a few days
# catches those; the channel history is used to skip what was already sent.
LOOKBACK_DAYS = 3

# The site sometimes uploads an old file again without changes. Solutions are compared with the
# files sent in this period, so that they are not sent twice.
SENT_FILES_DAYS = 60

DISCORD_MESSAGE_LIMIT = 2000
FILE_EXTENSIONS = ('.pdf', '.doc', '.docx', '.xls', '.xlsx', '.jpg', '.png')

CHINESE_NUMBERS = {c: i for i, c in enumerate('一二三四五六七八九十', start=1)}
NUMBER = r'(\d+|[一二三四五六七八九十])'
PROBLEM_RE = re.compile(rf'第{NUMBER}題(解答)?')
RELEASED_RE = re.compile(rf'第{NUMBER}題題目已於本日公[佈布]')
CHANGED_RE = re.compile(r'更換|更改|更新|更正|修正|勘誤|有誤')
SEMESTER_RE = re.compile(rf'(\d+)學年度第{NUMBER}學期')


class Announcement(NamedTuple):
    date: date
    message: str     # what is posted to Discord
    text: str        # the announcement itself
    file_urls: list  # files linked from the announcement itself


class ProblemPage(NamedTuple):
    url: str
    semester: tuple  # e.g. (115, 1), or None if it can't be read
    questions: dict  # problem number -> URL
    solutions: dict  # problem number -> URL


def squash(text):
    # The site's spacing is inconsistent ("第  1 學期"), so compare text without whitespace
    return ''.join(text.split())


def to_number(text):
    return CHINESE_NUMBERS.get(text) or int(text)


def parse_taiwan_date(text):
    # '115.12.25' -> date(2026, 12, 25). The site sometimes omits zero padding ('113.6.18').
    match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)', squash(text))
    if not match:
        return None
    year, month, day = map(int, match.groups())
    try:
        return date(year + 1911, month, day)
    except ValueError:
        return None


def format_taiwan_date(value):
    return f'{value.year - 1911}.{value.month:02}.{value.day:02}'


def parse_semester(text):
    match = SEMESTER_RE.search(squash(text))
    return (int(match[1]), to_number(match[2])) if match else None


def format_message(input_date, input_message):
    # Format the message with the date and message content
    if '\n' not in input_message:
        return f'{input_date}: {input_message}'
    else:
        return f'{input_date}:\n{input_message}'


def select_files(announcement, page):
    """Return (URLs of the files the announcement is about, names of files that should exist but don't)."""
    questions, solutions = page.questions, page.solutions
    semester = parse_semester(announcement.text)
    if semester and page.semester and semester != page.semester:
        # Same problem number, different semester: these would be the wrong files
        questions, solutions = {}, {}

    urls = list(announcement.file_urls)
    missing = []

    def add(number, is_solution):
        url = (solutions if is_solution else questions).get(number)
        if url:
            urls.append(url)
        else:
            missing.append(f'第{number}題{"解答" if is_solution else "題目"}')

    for sentence in re.split(r'[。！!\n]', announcement.text):
        sentence = squash(sentence)
        released = RELEASED_RE.search(sentence)
        if released:
            # A new problem comes with the solution of the previous one, unless that one is late
            number = to_number(released[1])
            add(number, is_solution=False)
            if number - 1 in solutions:
                urls.append(solutions[number - 1])
        elif CHANGED_RE.search(sentence):
            for number, solution in PROBLEM_RE.findall(sentence):
                add(to_number(number), is_solution=bool(solution))

    return list(dict.fromkeys(urls)), missing


def create_driver():
    # Set up ChromeDriver with options
    options = webdriver.ChromeOptions()
    options.add_argument('--headless')
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--disable-gpu')
    options.add_argument('--window-size=1920x1080')
    options.add_argument('--ignore-certificate-errors')
    options.add_argument('--allow-insecure-localhost')

    service = Service(executable_path=ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=options)
    print('Chrome version:', driver.capabilities['browserVersion'])
    print('ChromeDriver version:', driver.capabilities['chrome']['chromedriverVersion'])
    return driver


def read_announcements(driver, news_url):
    """Return the announcements on the news page, oldest first."""
    driver.get(news_url)
    table = driver.find_element(By.XPATH, '/html/body/div/table')

    announcements = []
    for row in reversed(table.find_elements(By.TAG_NAME, 'tr')):
        columns = row.find_elements(By.TAG_NAME, 'td')
        if len(columns) < 2:
            continue
        date_text, text = columns[0].text.strip(), columns[1].text
        announced_date = parse_taiwan_date(date_text)
        if not announced_date:
            print(f'[WARNING] Skipping a row without a valid date: {date_text!r}')
            continue

        links = [a.get_attribute('href') for a in columns[1].find_elements(By.TAG_NAME, 'a')]
        file_urls = [url for url in links if url and urlparse(url).path.lower().endswith(FILE_EXTENSIONS)]
        message = format_message(date_text, text)
        announcements.append(Announcement(announced_date, message, text, file_urls))
    return announcements


def read_problem_page(driver, problem_url):
    driver.get(problem_url)
    content = driver.find_element(By.XPATH, '/html/body/div')

    questions, solutions = {}, {}
    # Each problem is one paragraph: <a>第八題</a>（115.12.25∼116.01.08）<a>解答</a>
    for paragraph in content.find_elements(By.TAG_NAME, 'p'):
        match = PROBLEM_RE.match(squash(paragraph.text))
        if not match:
            continue
        number = to_number(match[1])
        for link in paragraph.find_elements(By.TAG_NAME, 'a'):
            url, label = link.get_attribute('href'), squash(link.text)
            if url and '解答' in label:
                solutions.setdefault(number, url)
            elif url and '題' in label:
                questions.setdefault(number, url)
    return ProblemPage(problem_url, parse_semester(content.text), questions, solutions)


def scrape(today):
    """Return (recent announcements, problem page)."""
    driver = create_driver()
    try:
        # Get the URLs of the news frame and the title frame
        driver.get(HOME_URL)
        news_url = driver.find_element(By.XPATH, '/html/frameset/frameset/frame[2]').get_attribute('src')
        title_url = driver.find_element(By.XPATH, '/html/frameset/frameset/frame[1]').get_attribute('src')
        print(f'URL of the news frame: {news_url}')
        print(f'URL of the title frame: {title_url}')

        recent = [a for a in read_announcements(driver, news_url)
                  if 0 <= (today - a.date).days <= LOOKBACK_DAYS]

        driver.get(title_url)
        problem_link = driver.find_element(By.XPATH, '/html/body/div/table/tbody/tr[3]/td/p/b/span/a')
        return recent, read_problem_page(driver, problem_link.get_attribute('href'))
    finally:
        driver.quit()


def find_recent_solutions(page, today):
    """Return (problem number, URL, upload date) of the solutions uploaded in the last few days."""
    recent = []
    for number, url in sorted(page.solutions.items()):
        response = requests.head(url, verify=False, timeout=60, allow_redirects=True)
        modified = response.headers.get('Last-Modified')
        if not response.ok or not modified:
            print(f'[WARNING] Can\'t tell when {url} was uploaded (HTTP {response.status_code})')
            continue
        upload_date = parsedate_to_datetime(modified).astimezone(TAIWAN_TZ).date()
        if 0 <= (today - upload_date).days <= LOOKBACK_DAYS:
            recent.append((number, url, upload_date))
    return recent


def format_solution_message(number, upload_date, semester):
    prefix = f'{semester[0]}學年度第 {semester[1]} 學期' if semester else ''
    return format_message(format_taiwan_date(upload_date), f'{prefix}第{number}題解答已上傳')


def download(url):
    """Return (file name, content)."""
    # The certificate is for *.nsysu.edu.tw, which doesn't cover www.math.nsysu.edu.tw
    response = requests.get(url, verify=False, timeout=60)
    response.raise_for_status()
    file_name = unquote(os.path.basename(urlparse(url).path))
    if file_name.lower().endswith('.pdf') and b'%PDF' not in response.content[:1024]:
        raise ValueError(f'{url} is not a PDF file')
    print(f'Downloaded {file_name}')
    return file_name, response.content


async def send(channel, message, urls):
    """Send the message with its files. Return the sizes of the files."""
    # Text and files go in one message: either everything is sent or it is retried next run
    files = [download(url) for url in urls]
    print(f'[INFO] Sending message with {len(files)} file(s): {message}')
    await channel.send(message, files=[discord.File(io.BytesIO(content), filename=name) for name, content in files])
    return {len(content) for _, content in files}


async def post(announcements, page, solutions, today, token, guild_id, channel_id):
    """Send the announcements and solutions that are not in the channel yet. Return whether all went well."""
    succeeded = True
    # Only the REST API is used, so errors are raised here instead of leaving the bot hanging
    async with discord.Client(intents=discord.Intents.default()) as client:
        await client.login(token)
        guild = await client.fetch_guild(guild_id)
        channel = await guild.fetch_channel(channel_id)
        member = await guild.fetch_member(client.user.id)

        sent = []
        # Discord may change file names, so files are recognized by their size
        sent_sizes = set()
        # Without this permission Discord returns an empty history instead of an error
        if channel.permissions_for(member).read_message_history:
            days = SENT_FILES_DAYS if solutions else LOOKBACK_DAYS
            since = datetime.combine(today - timedelta(days=days), time(), TAIWAN_TZ)
            async for message in channel.history(after=since, limit=None):
                if message.author.id == client.user.id:
                    sent.append(squash(message.content))
                    sent_sizes.update(attachment.size for attachment in message.attachments)
        else:
            print('[WARNING] No "Read Message History" permission, only checking today\'s announcements')
            announcements = [a for a in announcements if a.date == today]
            solutions = []

        for announcement in announcements:
            message = announcement.message[:DISCORD_MESSAGE_LIMIT]
            if any(content.startswith(squash(message)) for content in sent):
                print(f'[INFO] Already sent: {message}')
                continue
            try:
                urls, missing = select_files(announcement, page)
                if missing:
                    print(f'[WARNING] Not found on {page.url}: {missing}')
                    note = f'\n（找不到{"、".join(missing)}的檔案，請至 {page.url} 查看）'
                    message = message[:DISCORD_MESSAGE_LIMIT - len(note)] + note
                    succeeded = False
                sent_sizes |= await send(channel, message, urls)
            except Exception:
                traceback.print_exc()
                succeeded = False

        # A solution usually comes with the announcement of the next problem. This sends the ones
        # that didn't: uploaded late, or the last of the semester. If an announcement failed, wait
        # for the next run, because it may include the solution.
        for number, url, upload_date in solutions if succeeded else []:
            try:
                if len(download(url)[1]) in sent_sizes:
                    print(f'[INFO] Already sent: solution of problem {number}')
                    continue
                sent_sizes |= await send(channel, format_solution_message(number, upload_date, page.semester), [url])
            except Exception:
                traceback.print_exc()
                succeeded = False
    return succeeded


def get_env(name):
    value = os.getenv(name)
    if not value:
        raise ValueError(f'{name} environment variable not set')
    return value


def main():
    # Load environment variables from .env file
    load_dotenv()
    token = get_env('DISCORD_TOKEN')
    guild_id = int(get_env('DISCORD_GUILD_ID'))
    channel_id = int(get_env('DISCORD_CHANNEL_ID'))
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    today = datetime.now(TAIWAN_TZ).date()
    print(f'Current Taiwan date: {today}')

    announcements, page = scrape(today)
    print(f'[INFO] {len(announcements)} announcement(s) in the last {LOOKBACK_DAYS} days')
    solutions = find_recent_solutions(page, today)
    print(f'[INFO] {len(solutions)} solution(s) uploaded in the last {LOOKBACK_DAYS} days')
    if not announcements and not solutions:
        return
    if not asyncio.run(post(announcements, page, solutions, today, token, guild_id, channel_id)):
        sys.exit(1)


if __name__ == '__main__':
    main()

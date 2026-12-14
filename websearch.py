"""
联网搜索：本机直接抓取 Bing 结果 + 网页正文。

不依赖"自带联网能力的大模型"，因此不需要额外的 API Key，也不受第三方免费额度限制。
bot.py 和 WebUI 的「模型与 API · 试搜」都用这一份实现。
"""
import re
import logging
import requests
from urllib.parse import urlparse
from bs4 import BeautifulSoup

_LEVELS = {'debug': logging.DEBUG, 'info': logging.INFO,
           'warning': logging.WARNING, 'error': logging.ERROR}

# 抓取时用的请求头，Bing 对无 UA 的请求会给不同意结果
_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
    'Accept-Language': 'zh-CN,zh;q=0.9',
}
_HOSTS = ('cn.bing.com', 'www.bing.com')
_TIMEOUT = 12


def web_search(query, max_results=6, logger=None):
    """抓 Bing 搜索结果，返回 [{'title','url','snippet','date'}]；两个域名都拿不到时返回 []。"""
    for host in _HOSTS:
        try:
            resp = requests.get(f'https://{host}/search',
                                params={'q': query, 'count': max(5, max_results * 2), 'setlang': 'zh-hans'},
                                headers=_HEADERS, timeout=_TIMEOUT)
            resp.encoding = 'utf-8'
            soup = BeautifulSoup(resp.text, 'html.parser')
            results = []
            for item in soup.select('li.b_algo'):
                link = item.select_one('h2 a')
                if not link or not link.get('href'):
                    continue
                caption = item.select_one('.b_caption p') or item.select_one('p')
                snippet = re.sub(r'\s+', ' ', caption.get_text(' ', strip=True)).strip() if caption else ''
                date_el = item.select_one('.b_no') or item.select_one('.b_caption span')
                results.append({
                    'title': re.sub(r'\s+', ' ', link.get_text(' ', strip=True)).strip(),
                    'url': link['href'],
                    'snippet': snippet[:400],
                    'date': (date_el.get_text(' ', strip=True)[:24] if date_el else ''),
                })
                if len(results) >= max_results:
                    break
            if results:
                return results
            _log('info', f'{host} 这次没给出可解析的结果条目，换下一个域名', logger)
        except Exception as e:
            _log('error', f'{host} 搜索抓取失败: {type(e).__name__}: {str(e)[:120]}', logger)
    return []


def fetch_page_text(url, max_chars=2000, logger=None):
    """抓取网页正文（去掉脚本、导航、表单），失败返回空字符串。"""
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT, allow_redirects=True)
        ctype = resp.headers.get('Content-Type', '')
        if 'html' not in ctype.lower() and 'text' not in ctype.lower():
            return ''
        resp.encoding = resp.apparent_encoding or 'utf-8'
        soup = BeautifulSoup(resp.text, 'html.parser')
        for junk in soup(['script', 'style', 'noscript', 'iframe', 'nav', 'footer', 'header', 'svg', 'form']):
            junk.decompose()
        main = soup.select_one('article') or soup.select_one('main') or soup.body or soup
        text = re.sub(r'[ \t\u3000]+', ' ', main.get_text('\n', strip=True))
        return re.sub(r'\n{2,}', '\n', text)[:max_chars]
    except Exception as e:
        _log('debug', f'网页正文抓取失败 {str(url)[:60]}: {type(e).__name__}', logger)
        return ''


def build_online_material(query, result_count=6, fetch_count=2, logger=None):
    """搜索并拼成给主模型看的参考资料；一条都没抓到时返回 None。"""
    results = web_search(query, int(result_count or 6), logger)
    if not results:
        _log('warning', f"联网搜索没有抓到任何结果，查询: '{query[:60]}'", logger)
        return None

    fetch_count = int(fetch_count or 0)
    blocks = []
    for idx, item in enumerate(results, 1):
        meta = f"来源：{urlparse(item['url']).netloc}" + (f" · {item['date']}" if item['date'] else '')
        block = f"[{idx}] {item['title']}\n{meta}\n{item['snippet']}"
        if idx <= fetch_count:
            body = fetch_page_text(item['url'], logger=logger)
            if body:
                block += f"\n页面内容摘录：{body}"
        blocks.append(block)

    _log('info', f'联网搜索抓到 {len(results)} 条结果（正文抓取 {min(fetch_count, len(results))} 页）', logger)
    return '\n\n'.join(blocks)


def _log(level, msg, logger):
    (logger or logging.getLogger()).log(_LEVELS[level], msg)

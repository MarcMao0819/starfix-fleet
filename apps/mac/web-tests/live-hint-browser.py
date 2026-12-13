"""Headless page: live_hint shows in full on the member page, and as a short rail line with a title."""
import json
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
SHOTS = Path.home() / '.worktrees' / 'live-hint-shots'
HINT_ACCESS = 'Starfix 没有辅助功能权限，Gemini 后台发话用不了'
HINT_WINDOW = 'Gemini 窗口被隐藏或不在当前桌面'
EN_ACCESS = "Starfix has no Accessibility permission, so Gemini background sending won't work"
EN_WINDOW = 'The Gemini window is hidden or not on the current desktop'
EN_SHORT = "Can't send"

ROSTER = [
    {'key': 'sec', 'name': '值班书记', 'role': 'secretary', 'backend': 'tmux', 'vendor': 'codex', 'live': 'idle'},
    {'key': 'lead', 'name': '观测舰长', 'role': 'captain', 'main': True, 'backend': 'tmux', 'vendor': 'claude', 'live': 'idle'},
    {'key': 'a', 'name': '观测员甲', 'role': 'crew', 'captain': 'lead', 'backend': 'tmux', 'vendor': 'agy',
     'live': None, 'live_hint': HINT_ACCESS},
    {'key': 'b', 'name': '记录员乙', 'role': 'crew', 'captain': 'lead', 'backend': 'tmux', 'vendor': 'gemini',
     'live': 'busy', 'live_hint': HINT_WINDOW},
    {'key': 'c', 'name': '闲着的人', 'role': 'crew', 'captain': 'lead', 'backend': 'tmux', 'vendor': 'Claude', 'live': 'idle'},
]


def rail_lines(page):
    return page.evaluate("""() => [...document.querySelectorAll('#membersCol .mrow')].map(row => {
        const line = row.querySelector('.ms');
        return {key: row.dataset.key || '', text: line ? line.textContent : '', title: line ? line.getAttribute('title') : null};
    })""")


def status_pills(page):
    return page.evaluate("""() => ['cmdMemberState', 'memberState'].map(id => {
        const el = document.getElementById(id);
        if (!el) return {id, missing: true};
        const visible = typeof el.checkVisibility === 'function' ? el.checkVisibility() : el.getClientRects().length > 0;
        return {id, text: el.textContent, state: el.dataset.state || '', visible};
    })""")


def show(page, lang):
    page.evaluate("""({roster, lang}) => {
        localStorage.clear();
        Fleet.setMembers(roster);
        Fleet.receiveBoard({
            crew: [], questions: [], exchanges: [], chat: [],
            captain: {awaiting_ids: [], pending_questions: 0},
            members: roster,
        });
        Fleet.setLang(lang, true);
    }""", {'roster': ROSTER, 'lang': lang})


def open_member(page, key):
    page.locator(f'#membersCol .mrow[data-key="{key}"]').click()
    expect(page.locator('#memberPane')).to_be_visible()


def visible_pill(page, text):
    pills = status_pills(page)
    shown = [pill for pill in pills if pill.get('visible') and pill.get('text') == text]
    assert shown, pills
    assert all(pill.get('state') == 'blocked' for pill in shown)
    return pills


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    report = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1680, 'height': 900}, reduced_motion='reduce')
        context.route('**/*', fixture['fixture'])
        context.add_init_script("window.posted=[]; window.webkit={messageHandlers:{fleet:{postMessage(data){ posted.push(data); }}}};")
        page = context.new_page()
        faults = []
        page.on('pageerror', lambda error: faults.append(str(error)))
        page.goto(fixture['ORIGIN'] + '/client.html')
        show(page, 'zh')
        page.locator('#membersCol .mrow[data-key="a"] .ms').hover()
        zh_rail = rail_lines(page)
        report['zh_rail'] = zh_rail
        assert any(line['key'] == 'a' and line['text'] == '发话受阻 · agy' and line['title'] == HINT_ACCESS for line in zh_rail)
        assert any(line['key'] == 'b' and line['text'] == '发话受阻 · gemini' and line['title'] == HINT_WINDOW for line in zh_rail)
        assert any(line['key'] == 'c' and line['title'] is None and '发话受阻' not in line['text'] for line in zh_rail)
        page.locator('#membersCol').screenshot(path=SHOTS / 'zh-rail.png')
        open_member(page, 'a')
        report['zh_member_a'] = visible_pill(page, HINT_ACCESS)
        page.screenshot(path=SHOTS / 'zh-member.png')
        open_member(page, 'b')
        report['zh_member_b'] = visible_pill(page, HINT_WINDOW)

        show(page, 'en')
        page.locator('#membersCol .mrow[data-key="a"] .ms').hover()
        en_rail = rail_lines(page)
        report['en_rail'] = en_rail
        assert any(line['key'] == 'a' and line['text'] == f"{EN_SHORT} · agy" and line['title'] == EN_ACCESS for line in en_rail)
        assert any(line['key'] == 'b' and line['title'] == EN_WINDOW and EN_SHORT in line['text'] for line in en_rail)
        assert any(line['key'] == 'c' and line['title'] is None for line in en_rail)
        page.locator('#membersCol').screenshot(path=SHOTS / 'en-rail.png')
        open_member(page, 'a')
        report['en_member_a'] = visible_pill(page, EN_ACCESS)
        page.screenshot(path=SHOTS / 'en-member.png')
        open_member(page, 'b')
        report['en_member_b'] = visible_pill(page, EN_WINDOW)
        browser.close()
    report['faults'] = faults
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (SHOTS / 'readout.txt').write_text(text + '\n', encoding='utf-8')
    print(text)
    assert not faults, faults


if __name__ == '__main__':
    main()

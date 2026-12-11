"""Check the visible handoff from the local send to the polled board bubble."""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import runpy

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('delivery-queue-browser.py')))


def check(browser, lang, shots):
    roster = [dict(fixture['ROSTER'][0], vendor='Claude'), *fixture['ROSTER'][1:]]
    page, errors = fixture['open_client'](browser, lang, roster)
    text = '请确认收件' if lang == 'zh' else 'Confirm receipt'
    badge = fixture['WORDS'][lang][-1]
    start = datetime(2000, 1, 1, microsecond=750000, tzinfo=timezone.utc)
    page.clock.install(time=start)
    page.clock.pause_at(start + timedelta(seconds=1))
    stamp = page.evaluate('new Date(Math.floor(Date.now()/1000)*1000).toISOString()')
    row = {'from': '负责人', 'to': 'Pilot', 'ts': stamp, 'text': text}
    fixture['board'](page, [row])
    page.locator('#sayInput').fill(text)
    page.locator('#sendBtn').click()
    sent, = fixture['sends'](page)
    page.evaluate("id => Fleet.deliveryResult(id, 'delivered', null, 'pilot')", sent['id'])
    expect(page.locator('#chatLog .bubble[data-id^="say-"] .delivery-tag')).to_have_text(badge)
    for tick in range(1, 7):
        page.clock.fast_forward(3000)
        fixture['board'](page, [row, dict(row, deliveryId=sent['id'], recipientKey='pilot')])
        bubbles = page.locator('#chatLog .bubble[data-id^="chat-"]')
        expect(bubbles).to_have_count(2)
        expect(bubbles.first.locator('.delivery-tag')).to_have_count(0)
        expect(bubbles.last.locator('.delivery-tag')).to_have_text(badge)
        expect(bubbles.last.locator('.delivery-tag')).to_be_visible()
        expect(page.locator('#chatLog .bubble[data-id^="say-"]')).to_have_count(0)
        assert page.locator('#sayNote').text_content() == ''
        assert page.locator('#sayNote').get_attribute('data-delivery-status') is None
        if shots and tick == 5:
            shots.mkdir(exist_ok=True, parents=True)
            page.locator('#chatLog').screenshot(path=shots / f'{lang}-15s.png')
    assert not errors, errors
    page.context.close()


def check_conflicts(browser):
    roster = [dict(fixture['ROSTER'][0], vendor='Claude'), *fixture['ROSTER'][1:]]
    page, errors = fixture['open_client'](browser, 'en', roster)
    start = datetime(2000, 1, 1, microsecond=750000, tzinfo=timezone.utc)
    page.clock.install(time=start)
    page.clock.pause_at(start + timedelta(seconds=1))
    stamp = page.evaluate('Math.floor(Date.now() / 1000)')

    def send(text):
        page.locator('#sayInput').fill(text)
        page.locator('#sendBtn').click()
        return fixture['sends'](page)[-1]['id']

    def reply(ident, status='delivered', key='pilot'):
        page.evaluate('([id, status, key]) => Fleet.deliveryResult(id, status, null, key)', [ident, status, key])

    def row(text, ident=None, key='pilot', **extra):
        value = {'from': '负责人', 'to': 'Pilot', 'ts': stamp, 'text': text, **extra}
        if ident:
            value.update(deliveryId=ident, recipientKey=key)
        return value

    def badges(expected):
        bubbles = page.locator('#chatLog .bubble[data-id^="chat-"]')
        expect(bubbles).to_have_count(len(expected))
        for i, status in enumerate(expected):
            tag = bubbles.nth(i).locator('.delivery-tag')
            if status is None:
                expect(tag).to_have_count(0)
            else:
                expect(tag).to_have_attribute('data-delivery-status', status)

    text = 'Identical journal entry'
    first = send(text)
    second = send(text)
    reply(second)
    old = row(text)
    fixture['board'](page, [old, old])
    badges([None, None])
    rows = [old, row(text, second), row(text, first, ts=stamp + 1)]
    fixture['board'](page, rows)
    badges([None, 'delivered', None])
    reply(first, 'failed', None)
    fixture['board'](page, rows)
    badges([None, 'delivered', None])

    # Replace the only tagged row in the 200-line board window with identical,
    # untagged text, then replay the earlier payload as a late response.
    filler = [row(str(i), ts=stamp + 2 + i) for i in range(199)]
    fixture['board'](page, [old, *filler])
    expect(page.locator('#chatLog .delivery-tag.delivered')).to_have_count(0)
    fixture['board'](page, rows)
    badges([None, None, None])

    literal = '（没送到）Wait'
    success = send(literal)
    reply(send('Wait'), 'failed', None)
    reply(success)
    fixture['board'](page, [row(literal), row(literal, success)])
    badges(['failed', 'delivered'])
    expect(page.locator('#chatLog .b-text').last).to_have_text(literal)

    renamed = send(text)
    page.evaluate('members => Fleet.setMembers(members)', [dict(roster[0], key='actual', name='New Pilot'),
                  dict(key='other', name='Pilot', role='crew'), *roster[1:]])
    rows = [row(text), row(text, renamed, 'other'), row(text, renamed, 'actual', to='New Pilot')]
    fixture['board'](page, rows)
    badges([None, None, None])
    reply(renamed, key='actual')
    badges([None, None, 'delivered'])
    expect(page.locator('#chatLog .bubble[data-id^="say-"]')).to_have_count(0)
    assert not errors, errors
    page.context.close()


def check_native_fallback(browser):
    page, errors = fixture['open_client'](browser, 'en')
    page.evaluate("() => { Fleet.state.boardUrl = location.origin + '/fallback.json'; Fleet.refreshBoard(); }")
    page.wait_for_function("posted.some(m => m.type === 'fetchBoard' && m.url.endsWith('/fallback.json'))")
    page.locator('#sayInput').fill('Queued here')
    page.locator('#sendBtn').click()
    sent, = fixture['sends'](page)
    page.evaluate("id => Fleet.deliveryResult(id, 'queued-wait')", sent['id'])
    row = {'from': '负责人', 'to': 'Pilot', 'text': 'Queued here', 'deliveryId': sent['id'], 'recipientKey': 'pilot'}
    for status in ('queued', 'delivered', 'recalled'):
        fixture['board'](page, [dict(row, deliveryStatus=status)])
        tag = page.locator('#chatLog .bubble[data-id^="chat-"] .delivery-tag')
        expect(tag).to_have_attribute('data-delivery-status', status)
        assert page.evaluate('Fleet.state.pendingDeliveries.length') == 0
    fixture['board'](page, [{'from': '负责人', 'to': 'Pilot', 'text': str(i)} for i in range(200)])
    expect(page.locator('#chatLog .bubble[data-id^="say-"]')).to_have_count(0)
    expect(page.locator('#chatLog .delivery-tag')).to_have_count(0)
    assert not errors, errors
    page.context.close()


def check_cold_literal(browser, lang, row):
    roster = [dict(fixture['ROSTER'][0], vendor='Claude'), *fixture['ROSTER'][1:]]
    page, errors = fixture['open_client'](browser, lang, roster)
    fixture['board'](page, [row])
    tag = page.locator('#chatLog .delivery-tag')
    expect(tag).to_have_count(1)
    retry = tag.locator('button[data-retry]')
    before = retry.count()
    if before:
        retry.first.click()
    else:
        tag.click()
    sends = fixture['sends'](page)
    assert (before, len(sends)) == (0, 0), (lang, before, len(sends))
    assert not errors, errors
    page.context.close()


def check_live_literal(browser, lang, sample):
    row, receipt = sample['row'], sample['receipt']
    assert row['text'].startswith('（没送到，排队失败）')
    assert not {'deliveryId', 'recipientKey', 'deliveryStatus'}.intersection(row)
    assert receipt[1:3] == ['delivered', None]
    roster = [dict(fixture['ROSTER'][0], key='actual', name=row['to'], vendor='Claude'), *fixture['ROSTER'][1:]]
    page, errors = fixture['open_client'](browser, lang, roster)
    try:
        page.locator('#sayInput').fill(row['text'])
        page.locator('#sendBtn').click()
        sent, = fixture['sends'](page)
        assert sent['text'] == row['text']
        local = page.locator('#chatLog .bubble[data-id^="say-"]')
        expect(local).to_have_count(1)
        # Replay the native argument array verbatim except for this page's new request ID.
        page.evaluate('([id, args]) => Fleet.deliveryResult(id, ...args.slice(1))', [sent['id'], receipt])
        expect(local.locator('.delivery-tag')).to_have_attribute('data-delivery-status', 'delivered')
        fixture['board'](page, [row])
        history = page.locator('#chatLog .bubble[data-id^="chat-"]')
        expect(history).to_have_count(1)
        result = dict(local=local.count(), pending=page.evaluate('Fleet.state.pendingDeliveries.length'),
                      retry=history.locator('button[data-retry]').count(),
                      delivered=page.locator('#chatLog .delivery-tag.delivered').count())
        assert result == dict(local=0, pending=0, retry=0, delivered=0), (lang, result)
        history.locator('.delivery-tag').click()
        assert fixture['sends'](page) == [sent]
        assert not errors, errors
    finally:
        page.context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--shots', type=Path)
    parser.add_argument('--literal-row', type=Path, help='Journal line written by DeliveryLiteralPrefixTests')
    parser.add_argument('--literal-bridge-sample', type=Path, help='Actual WebBridge callback arguments and journal row')
    args = parser.parse_args()
    literal_row = (json.loads(args.literal_row.read_text()) if args.literal_row else
                   {'from': '负责人', 'to': 'Pilot', 'text': '（没送到，排队失败）引文'})
    assert literal_row['text'].startswith('（没送到，排队失败）') and 'deliveryStatus' not in literal_row
    live_sample = (json.loads(args.literal_bridge_sample.read_text()) if args.literal_bridge_sample else
                   {'row': literal_row, 'receipt': ['sample', 'delivered', None]})
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for language in ('zh', 'en'):
            check_live_literal(browser, language, live_sample)
            print(language, 'live literal: local=0, pending=0, retry=0, delivered=0, sends=1')
            check_cold_literal(browser, language, literal_row)
            print(language, 'cold literal: retry buttons=0, new say=0')
            check(browser, language, args.shots)
            print(language, 'six polls including T+3 and T+15: OK')
        check_conflicts(browser)
        print('anonymous history, reversed receipts, window rollover, literal text and recipient changes: OK')
        check_native_fallback(browser)
        print('unnumbered native fallback, Codex pickup, recall and eviction: OK')

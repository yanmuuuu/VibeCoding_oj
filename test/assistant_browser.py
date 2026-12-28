"""Run from repository root with Playwright and Chrome installed."""
from playwright.sync_api import sync_playwright

with sync_playwright() as driver:
    browser = driver.chromium.launch(channel="chrome", headless=True)
    for width in (390, 1280):
        page = browser.new_page(viewport={"width": width, "height": 844})
        page.set_default_timeout(3500)
        page.set_content('<body class="lc-white assistant-view"><main class="content-chat" id="content"></main></body>')
        page.add_style_tag(path="web/css/style_v2.css")
        page.add_script_tag(path="web/js/pages/assistant.js")
        page.evaluate("""async () => {
            window.App = { ensureAuth: async () => {} };
            window.sent = [];
            window.fetch = async (url, options) => {
                if (url.endsWith('/chat')) {
                    sent.push(JSON.parse(options.body));
                    return new Response('event: done\\ndata: {"problems":[]}\\n\\n');
                }
                if (url.endsWith('/7')) return Response.json({turns:[{user:'历史',reply:'旧回答'}]});
                return Response.json({conversations:[{id:7,title:'旧对话'}]});
            };
            await renderAssistant(document.querySelector('main'));
        }""")
        assert not page.locator('select,input[type=checkbox]').count()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width < 600:
            page.click('#assistant-history-open')
        page.click('.assistant-history-item')
        page.get_by_text('旧回答').wait_for()
        page.fill('#assistant-input', '草稿')
        page.click('#assistant-new')
        assert not page.input_value('#assistant-input')
        page.fill('#assistant-input', '推荐简单题')
        page.press('#assistant-input', 'Enter')
        page.wait_for_function('sent.length === 1')
        assert page.evaluate('sent[0]') == {'conversation_id': None, 'message': '推荐简单题'}
        page.evaluate(r"""() => {
            window.parts = [];
            window.pipe = readAgentStream(new Response(new ReadableStream({
                start(c) { window.controller = c; }
            })), {onDelta: d => parts.push(d.text), onDone: () => parts.push('done')});
            const bytes = new TextEncoder().encode('event: delta\r\ndata: {"text":"你好"}\r\n\r\n');
            for (const b of bytes) controller.enqueue(Uint8Array.of(b));
        }""")
        page.wait_for_function("parts[0] === '你好'")
        page.evaluate(r"""async () => {
            controller.enqueue(new TextEncoder().encode('event: done\ndata: {}\n\n'));
            controller.close();
            await pipe;
        }""")
        assert page.evaluate('parts') == ['你好', 'done']
        page.add_script_tag(path="web/js/router.js")
        page.evaluate("""async () => {
            window.$ = s => document.querySelector(s);
            App.ensureAuth = async () => {};
            App.highlightNav = () => {};
            window.renderProblems = async main => { main.textContent = '题库'; };
            window.go = async path => {
                App._wanted = path;
                await App._drain();
            };
            await go('/problems');
            await go('/assistant');
            if (!document.querySelector('.assistant-page') || !App._entry) throw Error('entry');
            await App._entry.finished;
            await go('/problems');
            if (App._entry.effect.getKeyframes()[0].transform !== 'translateX(-24px)') throw Error('return');
            App._wanted = '/assistant';
            const pending = App._drain();
            App._wanted = '/problems';
            await pending;
            if ($('main').textContent !== '题库' || App.currentPage !== 'problems') throw Error('stale route');
        }""")
        page.emulate_media(reduced_motion="reduce")
        page.evaluate("go('/assistant')")
        assert page.evaluate("document.querySelector('main').getAnimations().length") == 0
        page.close()
    browser.close()
print("Assistant browser checks passed")

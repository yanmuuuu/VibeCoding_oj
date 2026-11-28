async function renderAssistant(main) {
    await App.ensureAuth();
    var prefs = { default_difficulty: '', skip_solved: false, focus_topics: [] };
    try {
        prefs = await agentRequest('GET', '/api/agent/prefs');
    } catch (e) {
        if (e.status === 401) {
            App.user = null;
            App.navigate('#/login');
            return;
        }
    }

    var conversationId = null;
    var difficultyTouched = false;
    var skipTouched = false;
    var sending = false;

    main.innerHTML = ''
        + '<div class="assistant-page">'
        + '<div class="assistant-head"><h2>题目助手</h2>'
        + '<button type="button" class="btn-secondary" id="assistant-new">新对话</button></div>'
        + '<div class="assistant-controls">'
        + '<label>难度 <select id="assistant-difficulty">'
        + '<option value="">不限</option>'
        + '<option value="简单">简单</option>'
        + '<option value="中等">中等</option>'
        + '<option value="困难">困难</option>'
        + '</select></label>'
        + '<label class="assistant-skip"><input type="checkbox" id="assistant-skip"> 跳过已 AC</label>'
        + '</div>'
        + '<div id="assistant-log" class="assistant-log"></div>'
        + '<form id="assistant-form" class="assistant-form">'
        + '<textarea id="assistant-input" rows="3" maxlength="4000" placeholder="推荐几道二叉树的题，或讲一下第 3 题"></textarea>'
        + '<button type="submit" class="btn-primary" id="assistant-send">发送</button>'
        + '</form></div>';

    var difficulty = document.getElementById('assistant-difficulty');
    var skip = document.getElementById('assistant-skip');
    var log = document.getElementById('assistant-log');
    var form = document.getElementById('assistant-form');
    var input = document.getElementById('assistant-input');
    var send = document.getElementById('assistant-send');
    difficulty.value = prefs.default_difficulty || '';
    skip.checked = !!prefs.skip_solved;

    difficulty.addEventListener('change', function () { difficultyTouched = true; });
    skip.addEventListener('change', function () { skipTouched = true; });
    document.getElementById('assistant-new').addEventListener('click', function () {
        if (sending) return;
        conversationId = null;
        log.innerHTML = '';
    });

    form.addEventListener('submit', async function (event) {
        event.preventDefault();
        if (sending) return;
        var text = input.value.trim();
        if (!text) return;
        sending = true;
        send.disabled = true;
        input.disabled = true;
        var turn = document.createElement('section');
        turn.className = 'assistant-turn';
        var ask = document.createElement('p');
        ask.className = 'assistant-ask';
        ask.textContent = text;
        var reply = document.createElement('div');
        reply.className = 'assistant-reply';
        var explanation = document.createElement('div');
        explanation.className = 'assistant-explanation';
        explanation.style.display = 'none';
        var cards = document.createElement('div');
        cards.className = 'assistant-cards';
        turn.appendChild(ask);
        turn.appendChild(reply);
        turn.appendChild(explanation);
        turn.appendChild(cards);
        log.appendChild(turn);
        log.scrollTop = log.scrollHeight;
        input.value = '';

        var payload = { conversation_id: conversationId, message: text };
        if (difficultyTouched) payload.difficulty = difficulty.value;
        if (skipTouched) payload.skip_solved = skip.checked;

        var completed = false;
        var aborted = false;
        try {
            var response = await fetch('/api/agent/chat', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (response.status === 401) {
                aborted = true;
                App.user = null;
                App.navigate('#/login');
                return;
            }
            if (!response.ok) {
                var errBody = await response.json().catch(function () { return {}; });
                reply.textContent = errBody.message || '助手暂时无法回答';
            } else {
                await readAgentStream(response, {
                    onMeta: function (data) {
                        if (data && data.conversation_id != null) conversationId = data.conversation_id;
                    },
                    onDelta: function (data) {
                        if (!data || !data.text) return;
                        if (data.field === 'explanation') {
                            explanation.style.display = '';
                            explanation.textContent += data.text;
                        } else {
                            reply.textContent += data.text;
                        }
                        log.scrollTop = log.scrollHeight;
                    },
                    onDone: function (data) {
                        if (completed === 'error') return;
                        completed = true;
                        renderAssistantCards(cards, data && data.problems);
                    },
                    onError: function () {
                        completed = 'error';
                        cards.innerHTML = '';
                    }
                });
            }
        } catch (e) {
            completed = false;
        } finally {
            if (!aborted && completed !== true) {
                var note = document.createElement('p');
                note.className = 'assistant-incomplete';
                note.textContent = '本轮没有完成';
                turn.appendChild(note);
            }
            sending = false;
            send.disabled = false;
            input.disabled = false;
            input.focus();
        }
    });
}

function renderAssistantCards(container, problems) {
    container.innerHTML = '';
    (problems || []).forEach(function (problem) {
        var link = document.createElement('a');
        link.className = 'assistant-card';
        link.href = problem.href || '#/problems/' + problem.id;
        var no = document.createElement('span');
        no.className = 'assistant-no';
        no.textContent = '#' + (problem.display_index != null ? problem.display_index : '');
        var title = document.createElement('span');
        title.className = 'assistant-title';
        title.textContent = problem.title || '';
        var diff = document.createElement('span');
        diff.className = 'assistant-diff';
        diff.textContent = problem.difficulty || '';
        var reason = document.createElement('p');
        reason.className = 'assistant-reason';
        reason.textContent = problem.reason || '';
        link.appendChild(no);
        link.appendChild(title);
        link.appendChild(diff);
        link.appendChild(reason);
        container.appendChild(link);
    });
}

async function readAgentStream(response, handlers) {
    var reader = response.body.getReader();
    var decoder = new TextDecoder();
    var buffer = '';
    while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        var parts = buffer.split('\n\n');
        buffer = parts.pop();
        parts.forEach(function (block) { dispatchAgentEvent(block, handlers); });
    }
    if (buffer.trim()) dispatchAgentEvent(buffer, handlers);
}

function dispatchAgentEvent(block, handlers) {
    var event = 'message';
    var data = '';
    block.split('\n').forEach(function (line) {
        if (line.indexOf('event:') === 0) event = line.slice(6).trim();
        else if (line.indexOf('data:') === 0) data += line.slice(5).trim();
    });
    if (!data) return;
    var payload = {};
    try { payload = JSON.parse(data); } catch (e) { return; }
    if (event === 'meta' && handlers.onMeta) handlers.onMeta(payload);
    else if (event === 'delta' && handlers.onDelta) handlers.onDelta(payload);
    else if (event === 'done' && handlers.onDone) handlers.onDone(payload);
    else if (event === 'error' && handlers.onError) handlers.onError(payload);
}

async function agentRequest(method, path) {
    var response = await fetch(path, { method: method, credentials: 'same-origin' });
    var data = await response.json().catch(function () { return {}; });
    if (!response.ok) {
        var error = new Error(data.message || '请求失败');
        error.status = response.status;
        throw error;
    }
    return data;
}

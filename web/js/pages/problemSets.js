async function renderProblemSets(main) {
    await App.ensureAuth();
    const sets = await API.getProblemSets();

    function pct(s) {
        const total = parseInt(s.total_count, 10) || 0;
        const solved = parseInt(s.solved_count, 10) || 0;
        return total > 0 ? Math.round(solved * 100 / total) : 0;
    }

    main.innerHTML = `
        <div class="page-container">
            <h2>题单 / 训练计划</h2>
            <p class="filter-hint">内置训练计划和私人题单均按已有 AC 记录计算进度。</p>
            <button id="new-set" class="btn-primary">新建题单</button>
            <div class="set-grid">
                ${sets.map(s => `
                    <div class="set-card clickable" data-href="#/sets/${s.id}">
                        <div class="set-card-title">${escapeHtml(s.title)}</div>
                        <div class="set-card-desc">${escapeHtml(s.description)}</div>
                        <div class="set-card-meta">
                            ${s.id.startsWith('mine-') ? '<span class="diff-badge">私人</span>' : s.difficulty ? difficultyBadge(s.difficulty) : '<span class="diff-badge">全部</span>'}
                            <span>${s.solved_count || 0}/${s.total_count || 0} 已完成</span>
                        </div>
                        <div class="progress-bar"><span style="width:${pct(s)}%"></span></div>
                    </div>
                `).join('')}
            </div>
        </div>`;

    main.querySelector('#new-set').onclick = () => editProblemSet(main);
    main.querySelectorAll('.set-card').forEach(card => {
        card.addEventListener('click', () => App.navigate(card.dataset.href));
    });
}

async function renderProblemSetDetail(main) {
    await App.ensureAuth();
    const setId = main.dataset.setId || 'all';
    const set = await API.getProblemSet(setId);
    const solved = set.problems.filter(p => p.solved).length;
    const total = set.problems.length;
    const percent = total > 0 ? Math.round(solved * 100 / total) : 0;

    main.innerHTML = `
        <div class="page-container">
            <a href="#/sets" class="back-link">← 返回题单</a>
            <h2>${escapeHtml(set.title)}</h2>
            <p class="filter-hint">${escapeHtml(set.description)}</p>
            ${set.id.startsWith('mine-') ? `
                <button class="btn-primary" id="edit-set">编辑题单</button>
                <button class="btn-sm btn-danger" id="delete-set">删除题单</button>` : ''}
            <div class="stats-cards">
                <div class="stat-card"><div class="stat-num">${solved}</div><div class="stat-label">已完成</div></div>
                <div class="stat-card"><div class="stat-num">${total}</div><div class="stat-label">题目数</div></div>
                <div class="stat-card"><div class="stat-num">${percent}%</div><div class="stat-label">完成率</div></div>
            </div>
            <table class="data-table">
                <thead><tr><th>状态</th><th>#</th><th>题目</th><th>难度</th><th>通过率</th><th>时间</th><th>内存</th></tr></thead>
                <tbody>
                    ${set.problems.length ? set.problems.map(p => `
                        <tr class="clickable" data-href="#/problems/${p.id}">
                            <td>${p.solved ? '<span style="color:#4caf50;font-weight:bold;">AC</span>' : '<span style="color:#999;">未完成</span>'}</td>
                            <td>${p.display_index != null ? p.display_index : p.id}</td>
                            <td>${escapeHtml(p.title)}</td>
                            <td>${difficultyBadge(p.difficulty)}</td>
                            <td>${p.acceptance_rate || 0}%</td>
                            <td>${p.time_limit}s</td>
                            <td>${p.memory_limit}MB</td>
                        </tr>`).join('') : '<tr><td colspan="7" class="empty-hint">这个题单暂无题目</td></tr>'}
                </tbody>
            </table>
        </div>`;

    if (set.id.startsWith('mine-')) {
        main.querySelector('#edit-set').onclick = () => editProblemSet(main, set);
        main.querySelector('#delete-set').onclick = async () => {
            if (!await showConfirm('确定删除此题单？提交记录将保留。', { danger: true })) return;
            try {
                await API.del('/api/problem-sets/' + set.id);
                App.navigate('#/sets');
            } catch (e) { showToast(e.message, 'error'); }
        };
    }
    main.querySelectorAll('tr.clickable').forEach(row => {
        row.addEventListener('click', () => App.navigate(row.dataset.href));
    });
}

async function editProblemSet(main, set) {
    const page = main.querySelector('.page-container');
    if (page.querySelector('.set-form')) return;
    const form = document.createElement('form');
    form.className = 'set-form';
    form.innerHTML = `
        <h3>${set ? '编辑' : '新建'}私人题单</h3>
        <label>题单名称<input name="title" required maxlength="60" placeholder="例如：本周复习"></label>
        <input type="search" aria-label="搜索题目" placeholder="按题号或标题筛选">
        <div class="set-options">加载题目中…</div>
        <div><button class="btn-primary" disabled>保存</button>
        <button type="button" class="btn-sm">取消</button></div>`;
    page.querySelector('h2').after(form);
    const title = form.elements.namedItem('title');
    title.value = set?.title || '';
    title.focus();
    form.querySelector('[type=button]').onclick = () => form.remove();
    const selected = new Set((set?.problems || []).map(p => p.id));
    const list = form.querySelector('.set-options');
    const save = form.querySelector('.btn-primary');
    const search = form.querySelector('[type=search]');
    function update() {
        save.disabled = !selected.size || selected.size > 500;
        save.textContent = `保存（已选 ${selected.size} / 500）`;
    }
    form.onsubmit = async event => {
        event.preventDefault();
        if (save.disabled || !title.value.trim()) return showToast('请填写名称并选择题目', 'error');
        save.disabled = true;
        try {
            const data = { title: title.value.trim(), question_ids: [...selected].join(',') };
            const result = set ? await API.put('/api/problem-sets/' + set.id, data)
                               : await API.post('/api/problem-sets', data);
            if (!form.isConnected) return;
            if (set) await renderProblemSetDetail(main);
            else App.navigate('#/sets/' + result.id);
        } catch (e) { showToast(e.message, 'error'); update(); }
    };
    try {
        const problems = await API.getProblems();
        list.innerHTML = problems.map(p => `
            <label><input type="checkbox" value="${p.id}" ${selected.has(p.id) ? 'checked' : ''}>
            #${p.display_index} ${escapeHtml(p.title)}</label>`).join('') || '暂无公开题目';
        list.onchange = ({target}) => {
            if (target.checked) selected.add(+target.value);
            else selected.delete(+target.value);
            update();
        };
        search.oninput = () => {
            for (const row of list.children)
                row.hidden = !row.textContent.toLowerCase().includes(search.value.trim().toLowerCase());
        };
        update();
    } catch (e) { form.remove(); showToast(e.message, 'error'); }
}

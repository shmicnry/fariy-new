export function mountWebSearch(ui, parent, input, pickSource) {
    const {el, button, validateFields, api} = ui;
    const results = el('div', undefined, 'workspace-list');
    results.setAttribute('aria-live', 'polite');
    let queryRevision = 0;
    input.addEventListener('input', () => {
        queryRevision++;
        results.replaceChildren();
    });
    const submit = button('用 SearXNG 搜索', async () => {
        if (!validateFields(input)) return false;
        const revision = queryRevision;
        results.textContent = '搜索中…';
        try {
            const data = await api('search/web', 'POST', {query: input.value.trim()});
            if (revision !== queryRevision) return false;
            results.replaceChildren();
            if (!data.results.length) results.append(el('p', '没有匹配的网页。'));
            if (data.partial) results.append(el('p', '部分搜索引擎暂不可用。', 'muted'));
            for (const hit of data.results) {
                const row = el('article', undefined, 'memory-row');
                const link = el('a', hit.title);
                link.href = hit.url;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                row.append(link, el('p', hit.snippet));
                if (pickSource && link.protocol === 'https:') {
                    row.append(button('填入来源表单', () => { pickSource(hit); return false; }, 'secondary'));
                }
                results.append(row);
            }
        } catch {
            if (revision !== queryRevision) return false;
            results.textContent = '搜索失败，请检查本机 SearXNG 服务后重试。';
        }
        return false;
    }, 'secondary');
    input.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
            event.preventDefault();
            submit.click();
        }
    });
    parent.append(submit, results);
}

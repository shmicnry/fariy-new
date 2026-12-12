// The server accepts a numeric public post ID, never a free-form navigation URL.
export function publicPost(text) {
    const value = text.trim();
    if (!value) return '';
    return /^(?:https:\/\/www\.douyin\.com\/video\/)?([0-9]{1,32})\/?$/.exec(value)?.[1] ?? null;
}

export function feedPanel({ui, state, section, bar, note, input, select, run}) {
    const {el, api, button, showToast} = ui;
    const area = section('浏览抖音');
    const grid = el('div', undefined, 'home-grid');
    const target = input(grid, '作品编号或公开链接', 'input', {maxChars: 80});
    target.placeholder = '留空从首页开始';
    const count = select(grid, '最多浏览', Object.fromEntries([1, 2, 3, 4, 5].map(n => [n, n + ' 条'])));
    const start = button('开始浏览', async () => {
        const post = publicPost(target.value);
        if (post === null) {
            showToast('请输入数字编号或 https://www.douyin.com/video/数字。短链请使用自主探索任务。', 'error');
            target.focus();
            return false;
        }
        return run({activity: 'douyin', action: 'browse', count: Number(count.value), post_id: post});
    });
    area.append(grid, note('在后端 Mac 打开作品。每次切换前核对当前编号，无法验证时停下。浏览记录只证明页面出现过。'), bar(start));
    const posts = [...new Set(state.recent.flatMap(entry => entry.post_ids || []))].slice(0, 8);
    if (!posts.length) return;
    area.append(el('h4', '最近核对过的作品'));
    const ready = state.preferences.autonomous && state.preferences.auto_learn;
    area.append(note(ready ? '提交后，请到生活空间的任务里核对并批准。网页不一定提供可用于研读的正文。' :
        '启用自主活动和自动学习后，可把作品提交到生活空间的任务中审批。'));
    for (const post_id of posts) {
        const row = bar(el('span', post_id), button('再次打开', () =>
            run({activity: 'douyin', action: 'browse', post_id, count: 1}), 'secondary'));
        if (ready) {
            const learn = button('提交研读', async () => {
                const data = {kind: 'explore', activity: 'douyin', url: 'https://www.douyin.com/video/' + post_id};
                try {
                    await api('home/tasks', 'POST', data);
                    learn.replaceWith(note('已提交，请刷新任务列表查看。'));
                } catch (error) {
                    if (!error.message.startsWith('403 ')) throw error;
                    showToast('请检查生活空间的收录和学习权限。', 'error');
                }
                return false;
            });
            row.append(learn);
        }
        area.append(row);
    }
}

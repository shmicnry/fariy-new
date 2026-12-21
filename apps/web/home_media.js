import {displayTime} from './display-time.js';
const types = {read: '书籍', music: '音乐', video: '视频'};
const labels = {reading: '阅读进度', progress: '播放进度已核实', unverified: '播放未核实', opened: '仅打开应用'};

const checks = {
    snapshot_unavailable: '无法核对文件、窗口或播放控件',
    evidence_changed: '播放器、文件时长或控件状态与预期不符',
    clock_missing: '没有读到播放时钟',
    clock_stalled: '播放时钟没有前进',
    clock_jump: '播放进度变化过小或出现跳变',
    control_unavailable: '无法安全操作播放控件'
};
const receipts = {
    none: 'Fairy 未按键，',
    button_pressed: '已收到播放按钮回执，但',
    input_posted_effect_unverified: '已发出播放控制按键，但'
};

function playbackNotice(media) {
    if (media?.state !== 'unverified' ||
        typeof media.reason !== 'string' || !Object.hasOwn(checks, media.reason) ||
        typeof media.input_receipt !== 'string' || !Object.hasOwn(receipts, media.input_receipt)) return;
    return receipts[media.input_receipt] + checks[media.reason] + '。请先核对播放器的画面和进度，避免重复按键。';
}

export function activitySummary(item) {
    if ((item?.activity !== 'music' && item?.activity !== 'video') || item.action !== 'start') return item?.summary;
    if (item.status === 'completed' && item.verification === 'playback_unverified') {
        return playbackNotice(item.media) || item.summary;
    }
    if (item.status === 'blocked' && item.verification === 'unsafe_focus') {
        switch (item.playback_stage) {
            case 'initial_observe':
                return '首次观察时发现当前窗口不适合操作，Fairy 未按下播放键。';
            case 'pre_play_observe':
                return '播放前再次检查时发现当前窗口不适合操作，Fairy 未按下播放键。';
            case 'play_file':
                return '按键前的窗口安全检查未通过，Fairy 未按下播放键。';
            case 'post_play_observe':
                return '复查时窗口安全检查未通过。可能已播放，请先核对播放进度，避免重复按键。';
        }
    }
    return item?.summary;
}

export async function mediaPanel({ui, state, space, bar, note, section, select, update}) {
    if (space !== 'life') return;
    const {api, el, button, showToast} = ui;
    const area = section('阅读与影音复盘');
    let data;
    try {
        data = await api('home/media');
    } catch {
        area.append(note('暂时读不到进度，请刷新家中状态。'));
        return;
    }
    if (!data.items.length) {
        area.append(note('在居家设置里允许阅读、听歌或看视频，再把文件放到生活空间的书房与影音目录中。'));
        return;
    }
    const grid = el('div', undefined, 'home-grid');
    const byId = new Map(data.items.map(item => [item.id, item]));
    const source = select(grid, '生活空间文件', Object.fromEntries(data.items.map(item =>
        [item.id, types[item.kind] + ' · ' + item.title])));
    const score = select(grid, '这份文件的偏好', {'0': '正常选择', '1': '优先选择', '-1': '仅在我指定时选择'});
    const controls = el('div');
    const save = button('保存文件偏好', async () => {
        const item = byId.get(source.value);
        const selected = Number(score.value);
        await api('home/media/' + item.id + '/preference', 'PUT', {score: selected});
        item.score = selected;
    }, 'secondary');
    const draw = () => {
        const item = byId.get(source.value);
        score.value = String(item.score);
        controls.replaceChildren();
        const reading = item.kind === 'read';
        if (reading && !state.tools.includes('import')) {
            controls.append(note('内置阅读需要允许收录生活空间的资料。'));
            return;
        }
        let player;
        if (reading) {
            controls.append(note('每次从上次停下的位置接读约 1,200 字。读完后再指定这本书，会从开头重读。'));
        } else {
            const players = data.players[item.kind];
            if (!state.preferences.desktop_enabled || !players.length) {
                controls.append(note('请先允许桌面操作，并在 Mac 授权范围内允许对应的播放器。'));
                return;
            }
            player = select(controls, '播放应用', {'': '按文件格式自动匹配', ...Object.fromEntries(players.map(p => [p, p]))});
            controls.append(note('会在后端 Mac 上打开播放器。只有核对文件并看到播放时间前进，才记录播放进度。'));
        }
        const start = async explicit => {
            const task = {activity: item.kind, action: 'start'};
            if (explicit) task.source = item.id;
            if (player?.value) task.application = player.value;
            const result = await update('actions', 'POST', task);
            const uncertain = result.verification === 'playback_unverified' || result.status !== 'completed';
            showToast(activitySummary(result) || '请核对最近一次活动。', uncertain ? 'error' : 'success');
            return false;
        };
        controls.append(bar(button(reading ? '读这一份' : '播放这一份', () => start(true)),
            button('由 Fairy 选择' + types[item.kind], () => start(false), 'secondary')));
    };
    source.addEventListener('change', draw);
    area.append(grid, bar(save), controls);
    draw();
    if (!data.recent.length) return;
    area.append(el('h4', '最近的阅读与播放'));
    for (const entry of data.recent) {
        const item = byId.get(entry.source);
        if (!item) continue;
        const row = el('article', undefined, 'memory-row');
        row.append(el('h4', item.title + ' · ' + labels[entry.state]),
            note(displayTime(new Date(entry.at))), el('p', playbackNotice(entry) || entry.summary));
        if (entry.quote) row.append(note(entry.location), el('blockquote', entry.quote));
        area.append(row);
    }
}

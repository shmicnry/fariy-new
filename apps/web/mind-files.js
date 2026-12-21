import {displayTime} from './display-time.js';
import {linkMindRecord} from './workspace.js';

const pageSize = 20;
const previewNames = {audio:'播放语音', video:'播放视频', image:'查看图片', text:'阅读全文',
    pdf:'查看 PDF', download:'下载', none:'查看说明'};
const kindNames = {chat:'对话', memory:'记忆', course:'课程', goal:'目标', task:'任务'};
const hash = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const count = n => Number.isSafeInteger(n) && n >= 0;
const key = s => typeof s === 'string' && /^[a-z][a-z0-9_-]{0,47}$/.test(s);
const label = s => typeof s === 'string' && s.trim().length;

function validPage(data, zone) {
    if (!count(data?.total) || !count(data.pending) || !Array.isArray(data.zones)
        || !data.zones.every(z => key(z?.key) && label(z.title) && count(z.count))) return false;
    const keys = new Set(data.zones.map(z => z.key));
    return keys.size === data.zones.length && (!zone || keys.has(zone)) && Array.isArray(data.items)
        && data.items.length <= Math.min(pageSize, data.total) && data.items.every(item =>
            keys.has(item?.zone) && (!zone || item.zone === zone) && key(item.area)
            && [item.name, item.path, item.source, item.purpose, item.stage, item.reason].every(label)
            && !item.name.includes('/') && !item.path.includes('\\')
            && item.path.split('/').every(part => part && part !== '.' && part !== '..')
            && count(item.size) && count(item.references) && Number.isFinite(Date.parse(item.updated_at)));
}

function associations({el,button}, links, locate) {
    const section = el('section', undefined, 'file-links');
    for (const link of links) {
        if (!Object.hasOwn(kindNames, link?.kind) || !label(link.title)) continue;
        const row = el('div');
        row.append(el('strong', kindNames[link.kind] + ' · ' + link.title));
        if (label(link.text)) row.append(el('p', link.text));
        if (link.kind === 'chat' && label(link.turn_id)) {
            const anchor = el('a', '回到这轮对话');
            linkMindRecord(anchor, 'chat', 0, link.turn_id);
            row.append(anchor);
        } else if (['memory','goal','course'].includes(link.kind) && locate?.has(link.id)) {
            row.append(button('在星图中查看', () => { locate.show(link.id); return false; }, 'secondary'));
        }
        section.append(row);
    }
    if (section.children.length) section.prepend(el('h3', '关联记录'));
    else section.append(el('p', '暂无可核实的关联记录。', 'muted'));
    return section;
}

function provenance(el, item) {
    return [el('p', '来源　' + item.source), el('p', '用途　' + item.purpose),
        el('p', '保留依据　' + item.reason), el('code', item.area + '/' + item.path),
        el('small', item.size.toLocaleString('zh-CN') + ' 字节 · ' + displayTime(new Date(item.updated_at)))];
}

// The server rechecks the current file version and the session on every range request.
// A raw filesystem path or a supplied URL is never used as a media source.
async function previewFile(ui, root, signal, path, item) {
    const {el} = ui;
    const url = '/v2/' + path;
    const actions = el('div', undefined, 'button-row');
    const link = (text, href) => {
        const a = el('a', text, 'button button-secondary');
        a.href = href;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        actions.append(a);
        return a;
    };
    if (item.preview === 'pdf') link('打开 PDF', url);
    link('下载原件', url + '&download=true').download = item.name;
    const content = el('div', undefined, 'file-preview');
    root.append(content, actions);
    const failed = () => {
        if (!signal.aborted) content.replaceChildren(el('p', '无法预览，请刷新核对权限与文件版本，或尝试下载。', 'muted'));
    };
    if (item.preview === 'text') {
        try {
            const response = await ui.apiResponse(path, 'GET', undefined, signal);
            if (!/^text\/plain(?:;|$)/i.test(response.headers.get('content-type')) || item.size > 2 * 1024 ** 2) throw Error();
            const text = await response.text();
            if (!signal.aborted) content.append(el('pre', text || '空文件'));
        } catch { failed(); }
    } else if (['audio','video','image'].includes(item.preview)) {
        const image = item.preview === 'image';
        const player = el(image ? 'img' : item.preview);
        player.onerror = failed;
        if (image) player.alt = item.name;
        else {
            player.controls = true;
            player.playsInline = true;
            player.preload = 'metadata';
            player.setAttribute('aria-label', item.name);
        }
        signal.addEventListener('abort', () => {
            player.onerror = null;
            if (!image) player.pause();
            player.removeAttribute?.('src');
            if (!image) player.load?.();
        }, {once:true});
        player.src = url;
        content.append(player);
    }
}

function fileRow(ui, item, title, select, locate) {
    const {el} = ui;
    const row = el('details', undefined, 'file-entry');
    const heading = el('summary');
    const enabled = hash(item.id) && hash(item.version) && Object.hasOwn(previewNames,item.preview);
    const description = [enabled && previewNames[item.preview], title, item.stage, item.references + ' 条引用'];
    const name = item.preview === 'audio' && /^Fairy-语音-[0-9a-f-]{36}\./i.test(item.name)
        ? 'Fairy 语音 · ' + displayTime(new Date(item.updated_at)) : item.name;
    heading.append(el('strong', name), el('small', description.filter(Boolean).join(' · ')));
    row.append(heading);
    if (!enabled) {
        row.append(...provenance(el, item));
        return row;
    }
    const body = el('div', undefined, 'file-detail');
    row.append(body);
    row.ontoggle = async () => {
        const signal = select(row, body);
        if (!signal) return;
        body.replaceChildren(el('p', '正在核对文件和关联…', 'muted'));
        const base = 'files/organization/' + item.id;
        const version = '?version=' + item.version;
        try {
            const detail = await ui.api(base + version, 'GET', undefined, signal);
            if (signal.aborted) return;
            const current = detail?.item;
            if (current?.id !== item.id || current.version !== item.version || current.area !== item.area
                || current.path !== item.path || current.name !== item.name || current.size !== item.size
                || current.preview !== item.preview || !Array.isArray(detail.links)) throw Error();
            const source = el('details', undefined, 'file-source');
            source.append(el('summary', '来源与保留依据'), ...provenance(el, current));
            const media = el('div');
            body.replaceChildren(media, associations(ui, detail.links, locate), source);
            if (label(detail.reason)) media.append(el('p', detail.reason, 'muted'));
            if (current.preview !== 'none') await previewFile(ui,media,signal,base + '/content' + version,current);
        } catch (error) {
            if (signal.aborted) return;
            const message = /^(401|403)\b/.test(error?.message) ? '请重新核实主人权限。' : '文件或关联已更新，请刷新清单。';
            body.replaceChildren(el('p', message, 'muted'));
        }
    };
    return row;
}

export function fileList(ui, body, signal, locate) {
    const {el, api, button} = ui;
    const notice = el('p'), records = el('div');
    notice.setAttribute('role', 'status');
    body.append(notice, records);
    let selected, sequence = 0;
    function clear() {
        if (!selected) return;
        selected.request.abort();
        selected.body.replaceChildren();
        selected.row.open = false;
        selected = undefined;
    }
    signal.addEventListener('abort', clear, {once:true});
    async function read(value = '@recent', start = 0, modern = true) {
        const id = ++sequence;
        clear();
        const live = () => !signal.aborted && id === sequence;
        function select(row, content) {
            if (!live()) return;
            if (!row.open) {
                if (selected?.row === row) clear();
                return;
            }
            if (selected?.row === row) return;
            clear();
            selected = {row, body:content, request:new AbortController()};
            return selected.request.signal;
        }
        records.replaceChildren();
        notice.textContent = '正在读取识海文件…';
        const zone = value.startsWith('@') ? '' : value;
        const view = value.startsWith('@') ? value.slice(1) : 'all';
        try {
            const path = 'files/organization?offset=' + start + '&limit=' + pageSize
                + (modern ? '&view=' + view : '') + (zone ? '&zone=' + zone : '');
            const data = await api(path, 'GET', undefined, signal);
            if (!live()) return false;
            if (!validPage(data, zone)) throw Error();
            modern = typeof data.view === 'string';
            const controls = el('div', undefined, 'button-row'), filter = el('select');
            filter.setAttribute('aria-label', '文件分类');
            const option = (title,key) => filter.append(Object.assign(el('option',title), {value:key}));
            if (modern) {
                option('最近文件', '@recent');
                option('待确认 · ' + data.pending, '@pending');
            }
            option('全部分类', '');
            const titles = new Map();
            for (const group of data.zones) {
                titles.set(group.key, group.title);
                option(group.title + ' · ' + group.count, group.key);
            }
            filter.value = modern ? value : zone;
            const change = (to, offset = 0) => read(to, offset, modern);
            filter.onchange = () => ['','@recent','@pending'].includes(filter.value) || titles.has(filter.value)
                ? change(filter.value) : false;
            controls.append(filter, button('刷新', () => change(filter.value), 'secondary'));
            if (start) controls.append(button('上一页', () => change(filter.value, start - pageSize), 'secondary'));
            if (start || data.total > pageSize) controls.append(el('span', '第 ' + (1 + start / pageSize) + ' 页'));
            if (start + pageSize < data.total) controls.append(button('下一页', () => change(filter.value, start + pageSize), 'secondary'));
            records.append(controls);
            notice.textContent = '当前 ' + data.total + ' 份 · 各分类共 ' + data.pending + ' 份待确认'
                + (modern && view === 'recent' ? ' · 已收起系统、工具和备份' : '')
                + (data.partial ? '。部分目录尚未完成核对，当前仅显示已核对的文件。' : '');
            if (!data.items.length) records.append(el('p', '当前没有文件记录。'));
            for (const item of data.items) records.append(fileRow(ui,item,titles.get(item.zone),select,locate));
        } catch (error) {
            if (!live()) return false;
            notice.textContent = /^(401|403)\b/.test(error?.message) ? '仅主人可以查看，请重新登录。'
                : /^404\b/.test(error?.message) ? '当前服务版本尚不支持识海文件。' : '暂时无法读取识海文件，请检查连接。';
            records.replaceChildren(button('重新读取', () => read(), 'secondary'));
        }
        return false;
    }
    void read();
}

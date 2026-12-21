import {displayDates} from './display-time.js';
// Version 1 is data only. An unsupported card leaves the original message intact.
const actions = ['copy', 'speak', 'share', 'favorite', 'feedback'];
const feedbackOptions = [
    ['save', '保留这个样式'], ['compact', '更精简'], ['expanded', '更详细'],
    ['optimize', '优化排版'], ['auto', '自动选择'], ['undo', '撤销上次调整'],
];
const string = (value, max) => typeof value === 'string' && value.length <= max * 2
    && value.trim().length > 0 && Array.from(value).length <= max;
const revision = value => Number.isSafeInteger(value) && value >= 0;
const array = (values, max) => Array.isArray(values) && values.length >= 1 && values.length <= max;
const only = (value, keys) => value != null && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).every(key => keys.includes(key));

function officialArticle(url) {
    // Match the same canonical dated permalinks as world_news._article, before URL normalization.
    if (!string(url, 500)) return false;
    const cns = /^https:\/\/www\.chinanews\.com\.cn\/(?:gn|gj)\/(\d{4})\/(\d{2}-\d{2})\/\d{8}\.shtml$/.exec(url);
    const cctv = /^https:\/\/news\.cctv\.com\/(\d{4}\/\d{2}\/\d{2})\/ARTI[a-zA-Z0-9]{20}(\d{6})\.shtml$/.exec(url);
    if (!cns && !cctv) return false;
    const day = cns ? cns[1] + '-' + cns[2] : cctv[1].replaceAll('/', '-');
    const date = new Date(day);
    return date.getUTCFullYear() >= 1 && date.toISOString().slice(0, 10) === day
        && (!cctv || day.replaceAll('-', '').slice(2) === cctv[2]);
}

function validBlock(block, detailLimit) {
    if (!block || (block.title !== undefined && !string(block.title, 100))) return false;
    const fields = (...extra) => only(block, ['kind', 'title', ...extra]);
    const {kind, title, text, items, values, rows, url} = block;
    switch (kind) {
        case 'text': case 'heading': case 'quote': case 'details':
            return fields('text') && string(text, 2000);
        case 'list': case 'timeline':
            return fields('items') && array(items, 20) && items.every(item => string(item, 500));
        case 'metrics': case 'table':
            return fields('rows') && array(rows, 20) && (kind === 'metrics' || rows.length > 1)
                && rows.every((row,i) => array(row, 5) && row.length >= 2
                    && row.length === (kind === 'metrics' ? 2 : rows[0].length)
                    && row.every((cell,j) => string(cell, i && j === 1 && kind === "table" && row.length === 2 ? detailLimit : 300)));
        case 'progress':
            return fields('values') && array(values, 1) && Number.isFinite(values[0])
                && values[0] >= 0 && values[0] <= 100;
        case 'trend':
            return fields('values', 'text') && (text === undefined || string(text, 2000))
                && array(values, 60) && values.length >= 2
                && values.every(number => Number.isFinite(number) && Math.abs(number) <= 1e12);
        case 'article':
            return fields('text', 'url') && Boolean(title) && string(text, 2000) && officialArticle(url);
        default: return false;
    }
}

function publicURL(value) {
    if (!string(value, 1000) || !/^https:\/\/[a-z0-9.-]+\.[a-z]{2,}\/(?!\/)/.test(value) || /[^\x21-\x7e]/.test(value)) return;
    try {
        const url = new URL(value);
        const decoded = decodeURIComponent(value);
        if (!value.startsWith(url.origin + '/') || /[\s\\<>#()@\[\]\x00-\x1f]|%[\da-f]{2}|:\/\/.+:\/\/|login|session|token|passwd|secret|password|credential|api.?key|checkout|cart|logout|payment|purchase|createorder|subscribe|delete|redirect|sign(?:ature|in)|callback|oauth/i.test(decoded)) return;
        return url;
    } catch { return; }
}

function validDestinations({family,blocks,destinations:d}) {
    if (d === undefined) return true;
    if (family !== 'catalog' || !only(d,['source','items']) || !array(d.items,10000)) return false;
    const url = publicURL(d.source);
    return !!url && blocks.every(b => b.kind === 'text' || b.kind === 'table')
        && blocks.reduce((n,b)=>n+(b.rows ? b.rows.length-1 : 0),0) === d.items.length
        && d.items.every(item=>item === '' || publicURL(item)?.origin === url.origin);
}

function catalogLink(el, url, label) {
    const link = el('a', label + ' · ' + new URL(url).host,'dc-article');
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
}

export function validDynamicCard(card) {
    return only(card, ['version', 'family', 'revision', 'title', 'style', 'blocks', 'actions', 'destinations'])
        && card.version === 1 && revision(card.revision) && string(card.title, 100)
        && typeof card.family === 'string' && /^[a-z][a-z0-9_]{0,31}$/.test(card.family)
        && ['compact', 'standard', 'expanded'].includes(card.style)
        && array(card.actions, actions.length) && card.actions.every(name => actions.includes(name))
        && new Set(card.actions).size === card.actions.length
        && array(card.blocks, card.family === 'catalog' && card.destinations ? 529 : 16) && card.blocks.every(block => validBlock(block,
            card.family === "catalog" && Array.isArray(card.destinations?.items)
                ? Math.max(300, Math.min(2000, Math.floor(400000 / Math.max(1, card.destinations.items.length)))) : 300)) && validDestinations(card);
}

function trendLine(values) {
    const chart = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const line = document.createElementNS(chart.namespaceURI, 'polyline');
    const min = Math.min(...values), span = Math.max(...values) - min;
    const points = values.map((n, i) => (1 + 298 * i / (values.length - 1)) + ','
        + (span ? 50 - 44 * ((n - min) / span) : 28));
    line.setAttribute('points', points.join(' '));
    line.setAttribute('vector-effect', 'non-scaling-stroke');
    chart.setAttribute('viewBox', '0 0 300 56');
    chart.setAttribute('preserveAspectRatio', 'none');
    chart.setAttribute('role', 'img');
    chart.setAttribute('aria-label', '数据依次为 ' + values.join('、'));
    chart.append(line);
    return chart;
}

function renderBlock(el, {kind, title, text, items, rows, values, url}) {
    title = displayDates(title);
    text = displayDates(text);
    items = items?.map(displayDates);
    rows = rows?.map(row => row.map(displayDates));
    if (kind === 'article') {
        const link = el('a', undefined, 'dc-article');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.append(el('strong', title), el('span', text), el('span', '在新标签页打开', 'visually-hidden'));
        return link;
    }
    if (kind === 'details') {
        const details = el('details', undefined, 'dc-details');
        details.append(el('summary', title || '查看详情'), el('p', text));
        return details;
    }
    const group = el('div', undefined, 'dc-' + kind);
    if (title) group.append(el('h4', title));
    switch (kind) {
        case 'text': case 'heading': case 'quote':
            group.append(el(kind === 'quote' ? 'blockquote' : kind === 'heading' ? 'h4' : 'p', text));
            break;
        case 'list': case 'timeline': {
            const list = el(kind === 'timeline' ? 'ol' : 'ul');
            for (const item of items) list.append(el('li', item));
            group.append(list);
            break;
        }
        case 'metrics': {
            const metrics = el('dl');
            for (const [label,value] of rows) {
                const pair = el('div');
                pair.append(el('dt', label), el('dd', value));
                metrics.append(pair);
            }
            group.append(metrics);
            break;
        }
        case 'table': {
            const area = el('div', undefined, 'dc-scroll');
            area.tabIndex = 0;
            area.setAttribute('role', 'region');
            area.setAttribute('aria-label', title || '数据表');
            const table = el('table'), head = el('thead'), body = el('tbody');
            for (const [index, cells] of rows.entries()) {
                const row = el('tr');
                for (const value of cells) {
                    const cell = el(index ? 'td' : 'th', value);
                    if (!index) cell.scope = 'col';
                    row.append(cell);
                }
                (index ? body : head).append(row);
            }
            table.append(head, body);
            area.append(table);
            group.append(area);
            break;
        }
        case 'progress': {
            const meter = el('progress');
            meter.max = 100;
            meter.value = values[0];
            meter.setAttribute('aria-label', title || '进度');
            group.append(meter, el('strong', values[0] + '%'));
            break;
        }
        case 'trend':
            group.append(trendLine(values), el('span', values[0] + ' → ' + values.at(-1)));
            if (text) group.append(el('p', text));
            break;
    }
    return group;
}

function renderBody(el, card) {
    const body = el('div', undefined, 'dc-body');
    const folded = card.style === 'compact' && card.family === 'briefing'
        ? card.blocks.filter(block => block.kind === 'article').slice(3) : [];
    if (card.family === 'catalog') {
        if (card.blocks[0].kind === 'text') body.append(renderBlock(el, card.blocks[0]));
        const rows = card.blocks.flatMap(b => b.kind === 'table' ? b.rows.slice(1) : []);
        const limit = card.style === 'expanded' ? 6 : 3;
        const more = el('details', undefined, 'dc-details');
        more.append(el('summary', '其余 ' + Math.max(0,rows.length-limit) + ' 条'));
        if (rows.length > limit) more.append(el('small', '本卡已读 ' + rows.length + ' 条'));
        // Keep the message lightweight even for long public directories.
        let index = 0;
        const appendPage = () => {
          const end = Math.min(rows.length,index+100);
          while (index < end) {
            const i = index++, row = rows[i];
            const item = renderBlock(el, {kind:'text',text:row.join('\n')});
            const url = card.destinations?.items[i];
            if (url) item.append(catalogLink(el,url,'查看此条'));
            (i < limit ? body : more).append(item);
          }
          if (index < rows.length) {
            const load = el('button', '继续显示 · 还剩 ' + (rows.length-index) + ' 条');
            load.type = 'button';
            load.onclick = () => { load.remove(); appendPage(); };
            more.append(load);
          }
        };
        appendPage();
        if (rows.length > limit) body.append(more);
        if (card.destinations) body.append(catalogLink(el,card.destinations.source,'来源入口，可能需重新查询'));
        for (const b of card.blocks.filter(b => b.kind === 'text').slice(1)) body.append(renderBlock(el, b));
        return body;
    }
    for (const block of card.blocks) {
        if (card.family === 'comparison' && block.kind === 'table' &&
            block.rows[0].length === 2 && block.rows[0][0] === '项目' && block.rows[0][1] === '值') {
            body.append(renderBlock(el, {kind:'metrics', title:block.title, rows:block.rows.slice(1)}));
        } else if (block === folded[0]) {
            const more = el('details', undefined, 'dc-details');
            more.append(el('summary', '其余 ' + folded.length + ' 条报道'), ...folded.map(item => renderBlock(el, item)));
            body.append(more);
        } else if (!folded.includes(block)) body.append(renderBlock(el, block));
    }
    return body;
}

function feedbackMenu(ui, turn, report) {
    let current = turn.dynamic_card.revision, busy = false;
    const menu = ui.el('details', undefined, 'dc-feedback');
    const trigger = ui.el('summary', '调整样式');
    const choices = ui.el('div', undefined, 'dc-options');
    menu.ontoggle = () => {
        if (menu.open) menu.scrollIntoView({block:'center'});
    };
    const buttons = feedbackOptions.map(([action,label]) => ui.button(label, async () => {
        if (busy) return false;
        busy = true;
        for (const button of buttons) button.disabled = true;
        report('正在保存…');
        try {
            const result = await ui.api('dynamic-cards/' + encodeURIComponent(turn.id) + '/feedback', 'POST',
                {action,revision:current});
            if (!revision(result.revision) || !string(result.message, 2000)) throw Error();
            current = result.revision;
            report(result.message);
            menu.open = false;
            trigger.focus?.({preventScroll:true});
        } catch (error) {
            report(/^409\b/.test(error.message) ? '样式已更新，请在最近一张同类卡片上操作。' : '调整未完成，请重试。', true);
        } finally {
            busy = false;
            for (const button of buttons) button.disabled = false;
        }
        return false;
    }, 'secondary'));
    choices.append(...buttons);
    menu.append(trigger, ui.el('p', '只影响今后收到的同类卡片。'), choices);
    return menu;
}

function offerLinks(el, reply) {
    const day = reply.match(/^\d{4}-\d\d-\d\d/)?.[0];
    if (!day) return;
    const links = el('div', undefined, 'dc-links');
    const seen = new Set();
    for (const part of reply.split('\n\n').slice(1)) {
        const compare = part.startsWith('比价（未核价）：');
        const prefix = compare ? '比价（未核价）：' : '来源：';
        if (!part.startsWith(prefix) || (compare && !seen.size)) continue;
        for (const item of part.slice(prefix.length).split(' · ').slice(0,3)) {
            const match = /^\[([a-z0-9.-]+\.[a-z]{2,})\]\((https:\/\/[^()\s\\#]{1,1992})\)$/.exec(item);
            if (!match || !match[2].startsWith('https://' + match[1] + '/') || seen.has(match[2])) continue;
            let url;
            try { url = new URL(match[2]); } catch { continue; }
            if (url.host !== match[1] || (compare && !Array.from(url.searchParams.values()).includes(day))) continue;
            const name = ({'flights.ctrip.com':'携程','www.ly.com':'同程','kyfw.12306.cn':'铁路 12306'})[url.host] || url.host;
            const link = el('a', compare ? '去' + name + '比价 ↗' : '查看' + name + '报价 ↗');
            link.href = url.href;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.title = url.host;
            links.append(link);
            seen.add(match[2]);
        }
    }
    if (seen.size) return links;
}

// Keep per-message controls alive while the timeline refreshes or prepends history.
export function dynamicCard(ui, turn, speak, previous) {
    const {dynamic_card:card, reply, id, session_id:session} = turn;
    if (!card || !reply || turn.hidden_roles?.includes('assistant') || turn.reminder || turn.card_reminder || turn.card_response) return null;
    // A scheduled briefing is delivered without a user message. Deleted chats lose their controls.
    if (turn.hidden_roles?.includes('user')
        && !(turn.model_route?.provider === 'initiative' && turn.model_route.trigger === 'news_brief')) return null;
    if (!validDynamicCard(card)) return null;
    const signature = JSON.stringify([card, reply, session]);
    if (previous?.signature === signature) {
        previous.syncFavorite(turn);
        return previous;
    }
    const {el} = ui;
    const root = el('section', undefined, 'dynamic-card dc-' + card.style + (['offers','comparison','catalog'].includes(card.family) ? ' dc-' + card.family : ''));
    root.setAttribute('aria-label', displayDates(card.title));
    const header = el('div', undefined, 'dc-header');
    const body = renderBody(el, card);
    const priced = ['offers','catalog'].includes(card.family) || (card.family === 'comparison' &&
        card.blocks.some(b => b.kind === 'text' && b.text.endsWith(' · 以结算价为准')));
    const destinations = priced && !card.destinations && offerLinks(el, reply);
    if (destinations) body.append(destinations);
    const raw = el('p', reply, 'dc-original');
    raw.hidden = true;
    const toggle = ui.button('查看原文', () => {
        raw.hidden = !raw.hidden;
        body.hidden = !raw.hidden;
        toggle.textContent = raw.hidden ? '查看原文' : '查看卡片';
        return false;
    }, 'secondary');
    header.append(el('h3', displayDates(card.title)), toggle);
    root.append(header, body, raw);
    const controls = el('div', undefined, 'dc-actions');
    const status = el('p', '', 'dc-status');
    status.setAttribute('role', 'status');
    const report = (message, failed = false) => {
        status.textContent = message;
        status.setAttribute('data-error', String(failed));
        if (status.isConnected && root.contains?.(document.activeElement)) status.scrollIntoView({block:'nearest'});
    };
    const has = name => card.actions.includes(name);
    if (has('copy') && globalThis.navigator?.clipboard?.writeText) {
        controls.append(ui.button('复制', async () => {
            try {
                await navigator.clipboard.writeText(reply);
                report('已复制原文。');
            } catch { report('复制失败，请查看原文并手动复制。', true); }
            return false;
        }, 'secondary'));
    }
    let speechButton;
    if (has('speak') && speak) {
        speechButton = el('button', '朗读', 'button button-secondary');
        speechButton.type = 'button';
        speechButton.onclick = () => speak(turn);
        controls.append(speechButton);
    }
    if (has('share') && globalThis.navigator?.share) {
        controls.append(ui.button('分享', async () => {
            try { await navigator.share({title:card.title, text:reply}); }
            catch (error) { if (error.name !== 'AbortError') report('分享失败，请复制原文。', true); }
            return false;
        }, 'secondary'));
    }
    let syncFavorite = () => {};
    if (id && has('favorite')) {
        let favorite, saving = false, source;
        const update = value => {
            favorite = value;
            button.textContent = favorite ? '取消收藏' : '收藏';
            button.setAttribute('aria-pressed', String(favorite));
        };
        const button = ui.button('收藏', async () => {
            if (saving) return false;
            saving = true;
            const path = 'sessions/' + encodeURIComponent(session || 'legacy') + '/messages/' + encodeURIComponent(id) + '-assistant';
            try {
                const result = await ui.api(path, 'PATCH', {favorite:!favorite});
                if (result.favorite !== !favorite) throw Error();
                update(result.favorite);
                report(favorite ? '已收藏这条回答。' : '已取消收藏。');
            } catch { report('收藏状态未更新，请重试。', true); }
            finally { saving = false; }
            return false;
        }, 'secondary');
        syncFavorite = next => {
            if (!saving && next !== source) {
                source = next;
                update(Boolean(next.favorite_roles?.includes('assistant')));
            }
        };
        syncFavorite(turn);
        controls.append(button);
    }
    if (id && has('feedback')) controls.append(feedbackMenu(ui, turn, report));
    if (controls.children.length) root.append(controls);
    root.append(status);
    return {root, signature, speechButton, syncFavorite};
}

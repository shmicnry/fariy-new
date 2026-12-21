import {displayTime} from './display-time.js';
import {mountWebSearch} from './web-search.js';
import {saveConfig, facts, recordTitle, foldPanel, panelPair, sectionNav} from './workspace.js';
import {renderWorldExplorer, worldBasis, claimContext} from './explorers.js';

const courseSpaces = {life: '生活空间', work: '工作空间', research: '研究空间'};

async function courseRequest(ui, path, method, data) {
    try {
        return await ui.api(path, method, data);
    } catch (error) {
        if (/space_tool_disabled/.test(error.message)) throw Error('目标空间未允许收录。请在「Fairy 的家」检查空间设置。');
        if (/home_disabled|home_machine_changed/.test(error.message)) throw Error('请先在「Fairy 的家」检查居家活动授权。');
        if (/^40[49]|^410/.test(error.message)) throw Error('来源或空间已变化，请刷新后重新确认。');
        throw error;
    }
}

function courseImport(ui, box, source, review) {
    const {el, button, controlLabel, validateFields} = ui;
    if (source.quality?.expires_at) {
        box.append(el('p', '知识空间暂不支持按有效期自动撤回。带有效期的课程材料不能收录，仍可在学习中心查看。', 'muted'));
        return;
    }
    if (!source.source_eligible || !source.text?.trim()) return;
    const path = 'home/courses/' + encodeURIComponent(source.id);
    const target = el('select');
    target.append(new Option('请选择空间', ''));
    for (const [space, name] of Object.entries(courseSpaces)) target.append(new Option(name, space));
    controlLabel('目标知识空间', target, box, {required: true});
    const original = review.map(field => field.value);
    const unchanged = () => review.every((field, index) => field.value === original[index]);
    box.append(button('收录到知识库', async () => {
        if (!validateFields(target) || !Object.hasOwn(courseSpaces, target.value)) return false;
        if (!unchanged()) throw Error('请先保存复核结果，再收录当前版本。');
        const space = target.value, name = courseSpaces[space];
        const current = () => target.isConnected && !ui.viewSignal?.aborted && target.value === space && unchanged();
        const proposal = await courseRequest(ui, path + '?space=' + space, 'GET');
        if (!current()) return false;
        if (proposal.space !== space || proposal.revision !== source.revision ||
            proposal.source_version !== (source.source_version ?? 1)) {
            throw Error('课程材料已变化，请刷新后重新确认。');
        }
        const action = proposal.restore_id ? '重新收录' : '收录';
        const body = el('div', undefined, 'confirm-content');
        body.append(el('p', '将《' + source.title + '》第 ' + proposal.source_version + ' 版的原文收录到' + name +
            '。来源删除、失效、换版或设置有效期后，已收录的副本会撤回。'));
        if (proposal.restore_id) body.append(el('p', '你曾撤回这份资料。重新收录会创建新版本，之前的共享授权不会恢复。'));
        const actions = el('div', undefined, 'button-row dialog-actions');
        const confirm = button('确认' + action, async () => {
            if (!current() || !body.isConnected) return false;
            const result = await courseRequest(ui, path, 'POST', {...proposal, confirmed: true});
            if (!current() || !body.isConnected) return false;
            if (!result.id || result.space !== space) throw Error('暂时无法核实收录结果，请刷新目标空间。');
            ui.closeDialog();
            ui.showToast('已收录到' + name + '。');
            return false;
        }, 'primary');
        const cancel = button('取消', () => {
            if (!confirm.disabled) ui.closeDialog();
            return false;
        }, 'secondary');
        actions.append(cancel, confirm);
        body.append(actions);
        ui.openDialog(action + '到' + name, body, {variant: 'confirm', dismissOnBackdrop: false});
    }, 'secondary'));
}

function worldFields({el, controlLabel}, form) {
    const grid = el('div', undefined, 'field-grid');
    form.append(grid);
    const marker = controlLabel('对象标记', el('input'), grid, {maxChars:120, help:'可选，用于区分同名对象。'});
    const basis = el('select');
    for (const [key,label] of Object.entries(worldBasis)) basis.append(new Option(label,key));
    controlLabel('依据类型', basis, grid, {help:'直接观察的值须见于原文。预测由后续独立观察核对。'});
    const time = label => {
        const field = el('input');
        field.type = 'datetime-local';
        return controlLabel(label, field, grid, {help:'可选，按设备本地时间。'});
    };
    const from = time('生效时间'), to = time('截止时间');
    return () => {
        const data = {};
        if (marker.value.trim()) data.instance = marker.value.trim();
        if (basis.value && basis.value !== 'statement') data.basis = basis.value;
        for (const [key, field] of [['valid_from',from], ['valid_to',to]]) {
            if (!field.value && !field.validity?.badInput) continue;
            const date = new Date(field.value);
            if (!Number.isFinite(date.getTime())) throw Error('请填写完整的本地日期和时间。');
            data[key] = date.toISOString();
        }
        if (data.valid_to && data.valid_from >= data.valid_to) throw Error('截止时间需晚于生效时间。');
        return data;
    };
}

export async function renderKnowledge(ui) {
    const {
        el,
        api,
        panel,
        button,
        controlLabel,
        validateFields,
        confirmButton
    } = ui;
    const links = panel('添加网页来源');
    const linkFields = el('div', undefined, 'source-entry');
    links.append(linkFields);
    const title = controlLabel('材料标题', el('input'), linkFields, {maxChars: 160, required: true});
    const url = el('input');
    url.type = 'url';
    url.pattern = 'https://.+';
    url.title = '请输入公开网页的 HTTPS 地址。';
    controlLabel('网页地址', url, linkFields, {maxChars: 2000, required: true, help: '只读取公开 HTTPS 网页正文。'});
    linkFields.append(button('获取并添加材料', async () => {
        if (!validateFields(title, url)) return false;
        const result = await api('learning/links', 'POST', {
            url: url.value,
            title: title.value
        });
        if (result.status === 'failed') throw Error('网页获取失败，请检查地址、重定向、格式或网络后用新的提交重试');
        await ui.refresh()
    }));
    const sourceConfigs = await api('config');
    const sourceConfig = sourceConfigs[0] || {revision: 0};
    const refreshSettings = el('details', undefined, 'panel source-schedule');
    const summary = el('summary');
    summary.append(el('strong', '自动来源检查'), el('span',
        sourceConfig.source_refresh_enabled
            ? '每 ' + (sourceConfig.source_refresh_interval_hours ?? 24) + ' 小时 · 每日上限 ' + (sourceConfig.source_refresh_daily_limit ?? 5) + ' 次'
            : '未启用', 'muted'));
    refreshSettings.append(summary);
    const refreshEnabled = el('input');
    refreshEnabled.type = 'checkbox';
    refreshEnabled.checked = Boolean(sourceConfig.source_refresh_enabled);
    refreshEnabled.setAttribute('aria-label', '启用自动网页来源检查');
    const refreshToggle = el('label', undefined, 'check');
    refreshToggle.append(refreshEnabled, el('span', '按计划检查已登记的网页来源'));
    const refreshInterval = el('input');
    refreshInterval.type = 'number';
    refreshInterval.min = 1;
    refreshInterval.max = 168;
    refreshInterval.value = sourceConfig.source_refresh_interval_hours ?? 24;
    const refreshLimit = el('input');
    refreshLimit.type = 'number';
    refreshLimit.min = 0;
    refreshLimit.max = 50;
    refreshLimit.value = sourceConfig.source_refresh_daily_limit ?? 5;
    const allowedHosts = el('textarea');
    allowedHosts.value = (sourceConfig.source_allowed_hosts || []).join('\n');
    const schedule = el('div', undefined, 'field-grid');
    refreshSettings.append(refreshToggle, schedule);
    controlLabel('检查间隔（小时）', refreshInterval, schedule, {required: true});
    controlLabel('每日检查上限（次）', refreshLimit, schedule, {required: true, help: '手动刷新与自动检查共同计数。'});
    controlLabel(
        '允许的网页域名',
        allowedHosts,
        refreshSettings,
        {rows: 3, help: '每行一个，最多 50 个。支持 example.com 或 *.example.com，留空时沿用公网 HTTPS 规则。'}
    );
    refreshSettings.append(
        button('保存来源检查计划', async () => {
            if (!validateFields(refreshInterval, refreshLimit)) return false;
            await saveConfig(api, sourceConfig, {
                autonomous_paid: sourceConfig.autonomous_paid ?? false,
                source_refresh_enabled: refreshEnabled.checked,
                source_refresh_interval_hours: Number(refreshInterval.value),
                source_refresh_daily_limit: Number(refreshLimit.value),
                source_allowed_hosts: allowedHosts.value
                    .split('\n')
                    .map(value => value.trim())
                    .filter(Boolean),
            });
            await ui.refresh();
        })
    );
    const sources = panel('来源复核');
    sources.append(el('p', '有争议、不采纳或已过期的来源不参与检索。网页更新后，请先核对新原文并标为「一手来源」或「已交叉核对」。', 'muted'));
    const materials = await api('learning/sources');
    if (!materials.length) sources.append(el('p', '暂无可复核的来源。', 'workspace-empty'));
    for (const r of materials) {
        const record = el('details', undefined, 'record-disclosure source-record');
        const head = el('summary');
        head.append(recordTitle(ui, r.title), el('span', r.source_eligible ? '有效' : '不可用于检索', 'workspace-badge'));
        record.append(head);
        const box = el('div', undefined, 'disclosure-body');
        box.append(el('p', r.title, 'record-text'), el('p', '来源 ID ' + r.id, 'muted'), el('p', r.url || '手动导入', 'record-text'));
        if (r.text) {
            const preview = el('details', undefined, 'record-disclosure');
            preview.append(el('summary', '查看来源原文'));
            preview.addEventListener('toggle', () => {
                if (preview.open && preview.children.length === 1) preview.append(el('p', r.text, 'record-text'));
            });
            box.append(preview);
        }
        if (r.previous_diff) {
            box.append(el(
                'small',
                `与上版相比：新增 ${r.previous_diff.added_lines} 行，移除 ${r.previous_diff.removed_lines} 行`,
                'muted'
            ));
        }
        if (r.refresh_schedule?.next_check_at) {
            box.append(el(
                'small',
                '下次自动检查：' + displayTime(new Date(r.refresh_schedule.next_check_at)),
                'muted'
            ));
        }
        const select = el('select');
        for (const [v, t] of Object.entries({
                unreviewed: '尚未复核',
                primary: '一手来源',
                corroborated: '已交叉核对',
                disputed: '有争议',
                rejected: '不采纳'
            })) {
            const o = el('option', t);
            o.value = v;
            select.append(o)
        }
        select.value = r.quality?.rating || 'unreviewed';
        controlLabel('来源评级', select, box);
        const reason = el('textarea');
        if (r.quality?.method === 'owner_review' || select.value !== 'unreviewed') reason.value = r.quality?.reason ?? '';
        controlLabel('复核理由', reason, box, {rows: 2, maxChars: 2000, required: true});
        const expiry = controlLabel('有效期截止（可选）', el('input'), box, {
            help: '填写带时区的日期时间，例如 2026-12-01T00:00:00+08:00。设置有效期、标记有争议或不采纳，会立即撤回各知识空间的课程副本。'
        });
        expiry.value = r.quality?.expires_at ?? '';
        box.append(button('保存复核结果', async () => {
            if (!validateFields(reason)) return false;
            await api('learning/sources/' + r.id, 'PATCH', {
                revision: r.revision,
                rating: select.value,
                reason: reason.value,
                expires_at: expiry.value || null
            });
            await ui.refresh()
        }));
        courseImport(ui, box, r, [select, reason, expiry]);
        if (r.source_type === 'web_link' && r.url) {
            box.append(confirmButton(
                '检查并更新来源',
                '更新网页来源',
                '如果网页正文变化，系统会建立新版本并失效旧来源、旧课程及其派生记忆；需要重新复核新版本。',
                async () => {
                    const result = await api(
                        'learning/sources/' + r.id + '/refresh',
                        'POST',
                        {revision: r.revision}
                    );
                    if (result.status === 'failed') {
                        throw Error('来源刷新失败：' + (result.error || '未知错误'));
                    }
                    if (result.changed) await ui.refresh();
                },
                'secondary'
            ));
        }
        box.append(confirmButton(
            '删除这份来源',
            '删除来源',
            '引用它的课程、练习、测验结果、知识主张和对话派生内容会同时失效。',
            async () => {
                await api('records/' + r.id + '?revision=' + r.revision, 'DELETE');
                await ui.refresh()
            }
        ));
        record.append(box);
        sources.append(record);
    }
    const claims = await api('world/claims');
    const world = panel('实体与关系');
    links.before(world);
    renderWorldExplorer(ui, world, claims);
    let online;
    if (ui.capabilities?.web_search) {
        online = panel('联网搜索');
        online.classList.add('source-search');
        links.before(online);
        const query = controlLabel('搜索公开网页', el('input'), online, {
            required:true, maxChars:500, help:'提交的关键词会经本机 SearXNG 转发给搜索引擎。'
        });
        mountWebSearch(ui, online, query, hit => {
            title.value = Array.from(hit.title).slice(0,160).join('');
            url.value = hit.url;
            title.dispatchEvent(new Event('input'));
            url.dispatchEvent(new Event('input'));
            url.focus();
        });
    }
    const ledger = panel('主张列表');
    links.before(ledger);
    const search = el('input');
    search.type = 'search';
    search.setAttribute('aria-label', '搜索主张');
    search.placeholder = '匹配实体、关系或主张';
    const searchLabel = el('label', undefined, 'inline-field');
    searchLabel.append(el('span', '搜索主张'), search);
    const state = el('select');
    state.append(new Option('来源有效', 'eligible'), new Option('待复核来源', 'ineligible'), new Option('有不同主张', 'conflict'), new Option('全部状态', 'all'));
    const stateLabel = el('label', undefined, 'inline-field');
    stateLabel.append(el('span', '状态'), state);
    const toolbar = el('div', undefined, 'workspace-controls');
    toolbar.append(searchLabel, stateLabel);
    const rows = el('div', undefined, 'claim-list');
    ledger.append(facts(ui, [
        ['实体', new Set(claims.map(c => c.subject)).size],
        ['主张', claims.length],
        ['有分歧', claims.filter(c => c.conflicts_with?.length).length],
    ]), toolbar, rows);

    const form = panel('登记新主张');
    const identity = el('div', undefined, 'field-grid');
    form.append(identity);
    const subject = controlLabel('实体', el('input'), identity, {maxChars: 160, required: true});
    const predicate = controlLabel('关系', el('input'), identity, {maxChars: 160, required: true});
    const value = controlLabel('主张值', el('textarea'), form, {rows: 2, maxChars: 2000, required: true});
    const context = ui.capabilities?.world_context ? worldFields(ui, form) : null;
    const source = el('select');
    source.classList.add('source-select');
    source.append(new Option('请选择材料', ''), ...materials.filter(item => item.source_eligible).map(item => new Option(item.title, item.id)));
    controlLabel('引用材料', source, form, {required: true});
    const quote = controlLabel('原文依据', el('textarea'), form, {rows: 3, maxChars: 4000, required: true, help: '逐字摘录材料中的原文。'});
    form.append(button('登记知识主张', async () => {
        if (!validateFields(subject, predicate, value, source, quote)) return false;
        const qualifiers = context?.();
        if (qualifiers?.basis === 'observation' && !quote.value.includes(value.value.trim())) {
            throw Error('直接观察的主张值需出现在引用原文中。');
        }
        await api('world/claims', 'POST', {
            ...qualifiers,
            subject: subject.value,
            predicate: predicate.value,
            value: value.value,
            source_id: source.value,
            quote: quote.value
        });
        await ui.refresh()
    }));
    const draw = () => {
        rows.replaceChildren();
        const keyword = search.value.trim().toLocaleLowerCase();
        const match = claims.filter(c => (
            (state.value === 'all'
                || (state.value === 'eligible' && c.source_eligible)
                || (state.value === 'ineligible' && !c.source_eligible)
                || (state.value === 'conflict' && c.conflicts_with?.length)) &&
            [c.subject, c.instance, c.predicate, c.value].some(value => String(value ?? '').toLocaleLowerCase().includes(keyword))
        ));
        if (!match.length) rows.append(el('p', '没有符合条件的知识主张。', 'workspace-empty'));
        for (const c of match) {
            const card = el('article', undefined, 'memory-row');
            const evidence = el('details', undefined, 'record-disclosure');
            evidence.append(el('summary', '原文依据与修订'), el('blockquote', c.quote), el('p', '修订号 ' + c.revision + ' · 来源 ID ' + (c.source_ids || []).join('、'), 'muted'));
            card.append(
                el('h3', [c.subject,c.instance,c.predicate].filter(Boolean).join(' / ')),
                el('p', c.value, 'record-text'),
                el('small', [claimContext(c), c.source_eligible ? '来源当前有效' : '来源当前不参与检索',
                    '不同主张 ' + (c.conflicts_with?.length || 0) + ' 条'].filter(Boolean).join(' · ')),
                evidence,
                confirmButton(
                    '撤回这条主张',
                    '撤回知识主张',
                    '这条带出处的知识主张会退出当前知识与冲突判断。',
                    async () => {
                        await api('records/' + c.id + '?revision=' + c.revision, 'DELETE');
                        await ui.refresh()
                    }
                )
            );
            rows.append(card);
        }
    };
    search.addEventListener('input', draw);
    state.addEventListener('change', draw);
    draw();
    const claimsDesk = panelPair(ui, foldPanel(ui, form), ledger);
    claimsDesk.classList.add('task-sequence');
    const research = el('div', undefined, 'source-desk');
    links.before(research);
    if (online) research.append(online);
    research.append(links, sources, refreshSettings);
    sectionNav(ui, 'world', [
        ['关系图谱', world], ['知识主张', claimsDesk, claims.length], ['来源管理', research, materials.length]
    ]);
}

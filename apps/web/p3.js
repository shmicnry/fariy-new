import {displayTime} from './display-time.js';
import {saveConfig, distribution, facts, sectionNav, panelPair} from './workspace.js';

import {homePanel} from './home.js';
import {requestPanel} from './home_requests.js';

export function fileTarget(input, extensions = []) {
    const name = input.trim();
    if (name.startsWith('/')) return {query:'', path:name};
    if (/^[^.\\/][^\\/]*$/u.test(name) && extensions.some(ext => name.toLowerCase().endsWith(ext))) {
        return {query:name, path:null};
    }
}

export async function renderSkills(ui) {
    const {el, api, panel, button, controlLabel, validateFields, confirmButton} = ui;
    const acquired = panel('习得知识');
    const learned = await api('skills');
    if (!learned.length) {
        const courses = el('a', '前往学习中心', 'button button-secondary');
        courses.href = '#learning';
        acquired.append(el('p', '还没有完成验证的习得知识。', 'muted'), courses);
    }
    for (const skill of learned) {
        const row = el('article', undefined, 'memory-row');
        row.append(el('h3', skill.title), el('p', skill.summary || '已获得有来源的知识条目', 'muted'), el('small', '知识型条目 · 无执行权限'));
        acquired.append(row);
    }

    const registry = panel('可执行技能');
    acquired.before(registry);
    const skills = await api('skills/registry');
    const search = el('input');
    search.type = 'search';
    search.setAttribute('aria-label', '搜索技能');
    search.placeholder = '输入名称、用途或权限';
    const searchLabel = el('label', undefined, 'inline-field');
    searchLabel.append(el('span', '搜索技能'), search);
    const stateFilter = el('select');
    stateFilter.append(new Option('全部状态', ''), ...['未安装', '待授权', '已启用'].map(state => new Option(state)));
    const stateLabel = el('label', undefined, 'inline-field');
    stateLabel.append(el('span', '技能状态'), stateFilter);
    const filters = el('div', undefined, 'workspace-controls');
    filters.append(searchLabel, stateLabel);
    const grid = el('div', undefined, 'skill-library');
    const empty = el('p', '没有匹配的技能。', 'workspace-empty');
    const skillState = skill => !skill.installed ? '未安装' : !skill.enabled ? '待授权' : '已启用';
    const states = [...stateFilter.options].slice(1).map(({value}) => ({
        label: value, value, count: skills.filter(skill => skillState(skill) === value).length
    }));
    const desk = el('div', undefined, 'collection-desk');
    const tools = el('div', undefined, 'collection-tools');
    tools.append(distribution(ui, '全部技能', stateFilter, states), filters);
    const cards = el('div', undefined, 'collection-results');
    const heading = el('h3', '技能目录', 'collection-title');
    const visibleCount = el('small', '', 'muted');
    heading.append(visibleCount);
    cards.append(heading, empty, grid);
    desk.append(tools, cards);
    registry.append(desk);
    const apply = () => {
        const term = search.value.trim().toLocaleLowerCase();
        for (const row of grid.children) row.hidden = !row.dataset.skillName.includes(term) || (stateFilter.value !== '' && row.dataset.state !== stateFilter.value);
        const count = [...grid.children].filter(row => !row.hidden).length;
        visibleCount.textContent = count + ' 项';
        empty.hidden = count > 0;
    };
    search.addEventListener('input', apply);
    stateFilter.addEventListener('change', apply);
    const permissionNames = {
        'mac.open_app': '启动允许的应用', 'mac.read_status': '读取本机状态',
        'mac.write_file': '在允许目录创建文件', 'mac.read_ax': '读取应用界面结构',
        'learning.read': '读取学习资料', 'world.read': '读取世界主张', 'autonomy.read': '读取学习候选'
    };
    for (const skill of skills) {
        const row = el('article', undefined, 'memory-row skill-card');
        const stage = !skill.installed ? 1 : !skill.enabled ? 2 : 4;
        const state = skillState(skill);
        const head = el('div', undefined, 'skill-heading');
        const symbol = el('span', undefined, 'skill-symbol');
        const implementation = skill.implementation || '';
        symbol.append(ui.icon(implementation.startsWith('mac_') ? 'mac' : implementation.includes('search') ? 'world' : 'skills'));
        head.append(symbol, el('h3', skill.name), el('span', state, 'tag skill-state'));
        row.append(head, el('p', skill.purpose, 'skill-purpose'));
        const version = el('details', undefined, 'record-disclosure skill-version');
        const permissionList = el('ul', undefined, 'skill-permissions');
        for (const permission of skill.permissions) {
            const item = el('li');
            if (permissionNames[permission]) item.append(el('span', permissionNames[permission]));
            item.append(el('code', permission));
            permissionList.append(item);
        }
        version.append(el('summary', '版本 ' + skill.version + ' · ' + skill.permissions.length + ' 项权限'),
            el('p', '登记修订 ' + (skill.revision ?? '—'), 'muted'), permissionList);
        row.append(version);
        const accessText = skill.permissions.map(id => permissionNames[id] || id).join('、');
        row.dataset.stage = String(stage);
        row.dataset.state = state;
        row.dataset.skillName = [skill.name, skill.purpose, ...skill.permissions, ...skill.permissions.map(id => permissionNames[id] || '')].join(' ').toLocaleLowerCase();
        if (!skill.installed) {
            row.append(button('安装并检查', async () => {
                await api('skills/registry/' + skill.id + '/install', 'POST', {});
                await ui.refresh()
            }));
        } else if (!skill.enabled) {
            const expiry = el('input');
            expiry.type = 'number';
            expiry.min = 1;
            expiry.max = 1440;
            expiry.value = 60;
            row.append(el('p', '本次授权范围：' + accessText, 'route-note'));
            controlLabel('授权时长（分钟）', expiry, row, {required: true, help: '授权到期后自动失效。'});
            row.append(
                button('确认授权并启用', async () => {
                    if (!validateFields(expiry)) return false;
                    await api('skills/registry/' + skill.id + '/grant', 'POST', {
                        revision: skill.revision,
                        permissions: skill.permissions,
                        expires_minutes: Number(expiry.value),
                    });
                    await ui.refresh()
                })
            );
        } else {
            const output = el('pre', '', 'skill-output');
            row.append(
                el('p', '已启用，授权到期后自动失效。', 'muted')
            );
            let invokeControl;
            if (skill.implementation === 'mac_create_file') {
                const path = el('input');
                const content = el('textarea');
                const formats = Array.isArray(skill.planned_extensions)
                    ? skill.planned_extensions.filter(ext => typeof ext === 'string' && /^\.[a-z0-9]+$/.test(ext)) : [];
                controlLabel(formats.length ? '文件名或绝对路径' : '新文件路径', path, row, {maxChars: 2000, required:true,
                    help: formats.length ? '仅填文件名时保存到已授权的 workspace/results，支持 ' + formats.join('、')
                        + '。也可填写允许目录内的绝对路径。' : '填写允许目录内的绝对路径。'});
                controlLabel('文件正文', content, row, {rows: 4, maxChars: 65536});
                invokeControl = confirmButton(
                    '创建受控文件',
                    '创建允许文件',
                    'Fairy 将在允许目录内创建一个新文件。不会覆盖已有文件，并以回读哈希作为完成证据。',
                    async () => {
                        const target = fileTarget(path.value, formats);
                        if (!target || !validateFields(path, content)) {
                            ui.closeDialog();
                            if (!target) {
                                path.focus();
                                output.textContent = formats.length ? '请填写受支持的文件名或允许目录内的绝对路径。' : '请填写允许目录内的绝对路径。';
                            }
                            return false;
                        }
                        const result = await api('skills/registry/' + skill.id + '/invoke', 'POST', {...target, content: content.value});
                        output.textContent = JSON.stringify(result.result, null, 2);
                    }
                );
            } else {
                const input = el('input');
                input.placeholder = skill.implementation === 'learning_search'
                    ? '输入检索词'
                    : skill.implementation === 'mac_ax_tree'
                        ? '应用 Bundle ID；留空读取前台应用'
                        : skill.implementation === 'mac_open_app'
                            ? '输入允许列表中的准确应用名称'
                            : '此技能无需输入';
                if (['learning_search', 'mac_open_app', 'mac_ax_tree'].includes(skill.implementation)) {
                    const inputLabel = skill.implementation === 'mac_ax_tree'
                        ? '应用 Bundle ID（可选）'
                        : skill.implementation === 'mac_open_app'
                            ? '允许的应用名称'
                            : '检索关键词';
                    controlLabel(inputLabel, input, row, {maxChars: 1000});
                }
                invokeControl = button(skill.implementation === 'mac_open_app' ? '执行允许应用启动' : '只读执行一次', async () => {
                    if (input.isConnected && !validateFields(input)) return false;
                    const result = await api('skills/registry/' + skill.id + '/invoke', 'POST', {
                        query: input.value,
                        path: null,
                    });
                    output.textContent = JSON.stringify(result.result, null, 2);
                });
            }
            row.append(
                invokeControl,
                confirmButton(
                    '停用并撤销授权',
                    '停用技能',
                    '该技能当前的限时授权会立即撤销。',
                    async () => {
                        await api('skills/registry/' + skill.id + '/disable', 'POST', {});
                        await ui.refresh()
                    }
                ),
                output
            );
        }
        const actions = el('div', undefined, 'action-strip');
        const buttons = row.querySelectorAll(':scope > button');
        if (buttons.length) {
            buttons[0].before(actions);
            actions.append(...buttons);
        }
        if (skill.installed) {
            const settings = el('details', undefined, 'skill-settings');
            settings.append(el('summary', skill.enabled ? '执行与管理' : '设置授权'));
            while (version.nextSibling) settings.append(version.nextSibling);
            row.append(settings);
        }
        grid.append(row);
    }
    apply();
    sectionNav(ui, 'skills', [['可执行技能', registry, skills.length], ['习得知识', acquired, learned.length]]);
}

export async function renderMac(ui) {
    const {el, api, panel, button, controlLabel, validateFields} = ui;
    const status = await api('mac/status');
    const permission = value => value === true ? '已授权' : value === false ? '未授权' : '尚未探测';
    const statusPanel = panel('本机权限检查');
    const checkedAt = el('p', '', 'muted');
    const permissions = el('div');
    const boundaries = el('div', undefined, 'permission-boundaries');
    const boundaryDetails = el('details', undefined, 'record-disclosure');
    boundaryDetails.append(el('summary', '执行边界与桥接版本'), boundaries);
    const task = el('select');
    task.append(new Option('读取窗口结构', 'inspect'), new Option('打开允许的应用', 'open'), new Option('保存新文件', 'file'));
    const capability = el('p', '', 'route-note');
    let current = status;
    const drawCapability = () => {
        const requirements = {
            inspect: [current.helper_version ? '' : '连接 Fairy 本机桥', current.accessibility_permission === true ? '' : '在 macOS 设置中授予辅助功能权限'],
            open: [current.execute_action_available ? '' : '在 Fairy 授权范围登记应用并启用应用启动'],
            file: [current.file_create_action_available ? '' : '在 Fairy 授权范围登记目录并启用文件创建'],
        }[task.value].filter(Boolean);
        capability.textContent = requirements.length ? '还需处理 · ' + requirements.join('、') : '已满足本机前置条件。实际调用仍按技能授权检查。';
    };
    task.addEventListener('change', drawCapability);
    const showPermissions = state => {
        current = state;
        checkedAt.textContent = '最近检查 ' + displayTime(new Date());
        permissions.replaceChildren(facts(ui, [
            ['设备', state.platform + ' ' + (state.macos_version || '')],
            ['只读桥接', state.helper_version ? '已连接' : '未探测'],
            ['系统辅助功能', permission(state.accessibility_permission), state.accessibility_permission === true ? 'success' : 'neutral'],
            ['系统屏幕录制', permission(state.screen_recording_permission), state.screen_recording_permission === true ? 'success' : 'neutral'],
            ['应用启动', state.execute_action_available ? '允许列表已配置' : '未启用'],
            ['抖音作品核对', state.feed_evidence ? '支持作品编号' : '需要新版桌面助手'],
            ['微信单聊组件', state.wechat_read && state.wechat_send ? '可申请临时授权' : '仅可手工接力'],
            ['创建文件', state.file_create_action_available ? '允许目录已配置' : '未启用'],
        ]));
        boundaries.replaceChildren(
            el('p', state.arbitrary_shell || state.input_injection || state.screen_capture ? '高风险执行面已开启' : '常规技能未启用任意命令、输入注入和屏幕采集。居家操作另行授权。', 'route-note'),
            el('p', state.file_create_action_available ? '允许目录内已启用新文件创建，已有文件不会被覆盖。' : '允许目录内尚未启用文件创建。', 'muted'),
            el('p', state.helper_version ? '本机桥版本 ' + state.helper_version : '尚未探测到本机桥。', 'muted')
        );
        boundaryDetails.open ||= Boolean(state.arbitrary_shell || state.input_injection || state.screen_capture);
        drawCapability();
    };
    showPermissions(status);
    const scanBar = el('div', undefined, 'permission-scan');
    scanBar.append(checkedAt, button('重新检测本机权限', async () => showPermissions(await api('mac/status')), 'secondary'));
    statusPanel.append(scanBar, permissions);
    controlLabel('查看操作所需权限', task, statusPanel);
    statusPanel.append(capability, boundaryDetails);
    const apps = await api('mac/apps');
    const appPanel = panel('应用目录');
    appPanel.append(el('p', '读取应用名称和路径；启动需要单独的技能授权和确认。', 'muted'));
    const appDetails = el('details', undefined, 'record-disclosure');
    const appSummary = el('summary');
    appSummary.append(
        el('span', '来源与本地应用目录'),
        el('span', apps.applications.length + ' 个应用', 'disclosure-meta')
    );
    appDetails.append(appSummary);
    if (apps.applications.length) {
        const find = el('input');
        find.type = 'search';
        controlLabel('查找本机应用', find, appDetails);
        const entries = el('ul', undefined, 'permission-app-list');
        const drawApps = () => {
            const term = find.value.trim().toLocaleLowerCase();
            entries.replaceChildren();
            for (const app of apps.applications.filter(app => app.name.toLocaleLowerCase().includes(term))) {
                const item = el('li');
                item.append(el('span', app.name));
                if (app.allowed) item.append(el('small', '已列入允许范围', 'workspace-badge'));
                entries.append(item);
            }
            if (!entries.children.length) entries.append(el('li', '没有匹配的应用。', 'muted'));
        };
        find.addEventListener('input', drawApps);
        appDetails.append(entries);
        drawApps();
    } else appDetails.append(el('p', '没有读取到应用目录。', 'muted'));
    appPanel.append(appDetails);

    const filePanel = panel('允许目录浏览');
    const pathInput = el('input');
    const fileOutput = el('div');
    filePanel.append(el('p', '只能浏览配置中的允许目录；符号链接越界会拒绝。', 'muted'));
    controlLabel('目录绝对路径', pathInput, filePanel, {maxChars: 2000, required: true});
    filePanel.append(button('读取目录', async () => {
        if (!validateFields(pathInput)) return false;
        const result = await api('mac/files?path=' + encodeURIComponent(pathInput.value));
        fileOutput.replaceChildren(el('p', result.path, 'muted'));
        for (const item of result.entries) {
            fileOutput.append(el('p', item.kind + ' · ' + item.name + (item.symlink ? ' · 符号链接' : '')));
        }
    }), fileOutput);

    const resources = panelPair(ui, appPanel, filePanel);
    const configs = await api('config');
    const config = configs[0] || {
        revision: 0, daily_minutes: 45, pet_enabled: false,
        mac_allowed_apps: [], mac_allowed_paths: [],
        mac_execute: false, mac_file_write: false,
        autonomy_enabled: false, autonomy_daily_minutes: 30, autonomy_daily_items: 10
    };
    const scope = panel('Fairy 授权范围');
    const appInput = el('textarea');
    appInput.value = (config.mac_allowed_apps || []).join('\n');
    const pathConfig = el('textarea');
    pathConfig.value = (config.mac_allowed_paths || []).join('\n');
    const execute = el('input');
    execute.type = 'checkbox';
    execute.checked = Boolean(config.mac_execute);
    const installed = el('input');
    installed.type = 'checkbox';
    installed.checked = Boolean(config.mac_installed_apps);
    const installedLabel = el('label', undefined, 'check');
    installedLabel.append(installed, el('span', '允许使用本机已安装的应用（启动与已支持的常规操作）'));
    execute.setAttribute('aria-label', '允许启动允许列表应用');
    const fileWrite = el('input');
    fileWrite.type = 'checkbox';
    fileWrite.checked = Boolean(config.mac_file_write);
    fileWrite.setAttribute('aria-label', '允许在允许目录中创建新文件');
    const lines = input => input.value.split('\n').map(value => value.trim()).filter(Boolean);
    const scopes = el('div', undefined, 'scope-columns');
    const applications = el('div');
    const directories = el('div');
    scopes.append(applications, directories);
    scope.append(scopes);
    controlLabel('应用允许列表', appInput, applications, {rows: 3, help: '每行填一个应用名称或 Bundle ID，最多 16 项。'});
    controlLabel('目录允许列表', pathConfig, directories, {rows: 3, help: '每行填一个目录绝对路径，最多 16 项。'});
    const executeLabel = el('label', undefined, 'check');
    executeLabel.append(execute, el('span', '允许技能启动允许列表中的应用'));
    const fileWriteLabel = el('label', undefined, 'check');
    fileWriteLabel.append(fileWrite, el('span', '允许技能在允许目录中创建新文件'));
    applications.append(executeLabel, installedLabel, button('填入常用居家应用', async () => {
        appInput.value = [...new Set([...lines(appInput), 'Safari', 'Music', 'QuickTime Player',
            'Preview', 'Books', 'TextEdit', 'Chess', 'Calculator'])].join('\n');
        appInput.dispatchEvent(new Event('input'));
        execute.checked = true;
        return false;
    }, 'secondary'));
    applications.append(button('添加微信到允许列表', async () => {
        appInput.value = [...new Set([...lines(appInput), 'WeChat'])].join('\n');
        appInput.dispatchEvent(new Event('input'));
        ui.showToast('勾选允许应用启动并保存设备范围后，在家中单独申请微信权限。');
        return false;
    }, 'secondary'));
    directories.append(fileWriteLabel);
    scope.append(
        el('p', '文件操作只能创建新文件，不覆盖已有文件；写入后回读字节与 SHA-256。默认仅限列表。启用已安装应用后，账号、系统权限、消息和文件写入仍需各自授权。', 'muted'),
        button('保存设备范围', async () => {
            await saveConfig(api, config, {
                mac_allowed_apps: lines(appInput),
                mac_allowed_paths: lines(pathConfig),
                mac_execute: execute.checked,
                mac_installed_apps: execute.checked && installed.checked,
                mac_file_write: fileWrite.checked,
            });
            await ui.refresh();
        })
    );
    const requests = await requestPanel(ui);
    const home = await homePanel({...ui, requests}, config);
    sectionNav(ui, 'mac', [
        ['权限检测', statusPanel], ['授权范围', scope], ['资源浏览', resources], ['Fairy 的家', home],
        ['求助与授权', requests.panel]
    ]);
    requests.attach(ui.view.querySelector('[aria-controls="' + requests.panel.id + '"]'));
}

const {test} = require('node:test');
const assert = require('node:assert/strict');

test('software evidence distinguishes transfer, recovery and stale claims', async () => {
    const {softwareLines} = await import('../apps/web/home.js');
    const record = {application:'NewApp', goal:'搜索', level:'candidate', evidence:1, origin:'transfer',
        proof:'结果匹配', steps:['探索栏目','搜索'], reused:1, repairs:0, attempts:2, observations:4, subject:'私密参数'};
    const text = softwareLines(record).join(' ');
    assert.match(text, /迁移/);
    assert.match(text, /待复验/);
    assert.doesNotMatch(text, /私密参数|已掌握/);
    assert.match(softwareLines({...record, level:'recheck',origin:'repair'}).join(' '), /需重新核实.*修复/);
    assert.match(softwareLines({...record, level:'verified',evidence:3}).join(' '), /已验证.*3/);
});

test('idle study shows eligibility, evidence and no private fields', async () => {
    const {studyLines} = await import('../apps/web/home.js');
    const output = studyLines({ready:2, verified:1, used:1, limit:2, reason:'等待空闲', plans:[
        {application:'Sample', goal:'搜索', reason:'换样本复验', subject:'私人内容'}
    ], recent:[{application:'Studio',goal:'进入栏目',result:'已核实',title:'私人内容'}]}).join(' ');
    assert.match(output,/等待空闲/);
    assert.match(output,/Sample.*换样本复验/);
    assert.match(output,/Studio.*已核实/);
    assert.doesNotMatch(output,/私人内容/);
});

test('application inventory filters names, separates occupied and unknown profiles, omits paths', async () => {
    const {studyApps} = await import('../apps/web/home.js');
    const inventory = [{application:'Demo',state:'unavailable',detail:'未核实',path:'私人目录'},
        {application:'Studio',state:'busy',detail:'使用中'},
        {application:'Test',state:'ready',detail:'可练习'}];
    assert.deepEqual(studyApps(inventory, ''), ['Test · 可练习','Studio · 使用中','Demo · 未核实']);
    assert.deepEqual(studyApps(inventory, ' deMO '), ['Demo · 未核实']);
    assert.deepEqual(studyApps(undefined, ''), []);
});

test('lab budget, independent evidence and privacy', async () => {
    const {labLines} = await import('../apps/web/home.js');
    assert.deepEqual(labLines(undefined), []);
    const lines = labLines({minutes:30,seconds:63,ready:4,verified:1,reason:'就绪',
        applications:['Paper'], preparing:['候选'], plans:[{application:'Paper',goal:'验证',reason:'复验',sample:'指纹'}],
        recent:[],skills:[{application:'Paper',goal:'验证',level:'verified',evidence:2,steps:['选中'],repaired:true,
            sample:'指纹',method:'未知',path:'私人目录'}]}).join(' ');
    assert.match(lines,/1 分 3 秒.*30 分钟/);
    assert.match(lines,/仅.*虚拟/);
    assert.match(lines,/已修复/);
    assert.match(lines,/1 个环境按需构建/);
    assert.doesNotMatch(lines,/指纹|未知|私人目录/);
});

test('study inventory explains a blocked route once and never renders raw evidence',async()=>{
    const {studyApps}=await import('../apps/web/home.js');
    const entry={application:'App',detail:'待核实',lab:'缺授权',next_step:'缺授权',raw:'hidden'};
    assert.deepEqual(studyApps([entry],''),['App · 待核实｜缺授权']);
    assert.deepEqual(studyApps([{...entry,next_step:'在客体确认'}],''),['App · 待核实｜缺授权｜在客体确认']);
});

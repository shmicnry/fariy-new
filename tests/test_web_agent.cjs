const {test} = require("node:test");
const assert = require("node:assert/strict");
test("agent controls respect task state",async () => {
    const {workActions} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(workActions("running"), ["hold","cancel"]);
    assert.deepEqual(workActions("waiting"), ["resume","cancel"]);
    assert.deepEqual(workActions("done"), []);
    assert.deepEqual(workActions("unknown"), []);
});

test("batch requests keep selection, time and idempotency key", async () => {
    const {readRequest} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(readRequest("k",["a","b"],""), {key:"k", tools:["a","b"]});
    const future = new Date(Date.now()+60000).toISOString();
    assert.equal(readRequest("k",["a"],future).when,future);
    for (const args of [[[],""],[["a","a"],""],[["a"],"invalid"],[["a"],"2000-01-01"],[Array.from("abcdef"),""]]) {
        assert.equal(readRequest("k", ...args), null);
    }
});

test("public keyword and notification are explicit and bounded", async () => {
    const {readRequest} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(readRequest("k", [], "", "  公开题目 ", true),
        {key:"k", tools:[], topics:["公开题目"], deliver:true});
    assert.equal(readRequest("k", [], "", "  ", true), null);
    assert.deepEqual(readRequest("k", ["local"], "", "公开一\n公开二\r\n"),
        {key:"k",tools:["local"],topics:["公开一","公开二"]});
    assert.equal(readRequest("k", [], "", "重复\n重复"),null);
    assert.equal(readRequest("k", ["1","2","3","4","5"], "", "topic"), null);
});

test("only bounded progress is shown for a work receipt", async () => {
    const {workProgress} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(workProgress({}), []);
    assert.deepEqual(workProgress({progress:["检查",null,42,"重试"], next_step:"等待"}),["检查","重试","等待"]);
});

test("large directory preserves row destinations and stays bounded", async () => {
    const {validDynamicCard} = await import("../apps/web/dynamic-card.js");
    const blocks=[], items=[];
    const card={family:"catalog",version:1,revision:0,title:"List",actions:["copy"],style:"standard",
        blocks,destinations:{source:"https://data.example/list",items}};
    for(let start=0;start<10000;start+=19){
        const rows=[["选项","详情"]];
        for(let i=start;i<Math.min(start+19,10000);i++){rows.push(["R",String(i)]);items.push("");}
        blocks.push({kind:"table",rows});
    }
    assert.ok(validDynamicCard(card));
    blocks.at(-1).rows.push(["R","extra"]);items.push("");
    assert.ok(!validDynamicCard(card));
});

test("only a failed initial public read can retry once", async () => {
    const {explore}=require("../server/fairy/page_observer.cjs");
    for(const mode of ["closed","denied","blocked","changed"]){
        let calls=0;
        const page={url:()=>mode==="changed"?"https://other.example/":"about:blank",
            goto:async()=>{calls++;
                if(mode==="denied"||calls===2)return {ok:()=>false,status:()=>403};
                throw Error(mode==="blocked"?"net::ERR_BLOCKED_BY_CLIENT":"net::ERR_CONNECTION_CLOSED");
            }};
        try { await explore(page,{url:"https://catalog.example/", lesson:{price:false}, visible:true}); }
        catch (e) { assert.match(e.message,/net::ERR_/); }
        assert.equal(calls,mode==="closed"?2:1);
    }
});

test("only a bounded catalogue can keep long descriptions", async () => {
    const {validDynamicCard}=await import("../apps/web/dynamic-card.js");
    const row=["R","x".repeat(2000)];
    const card={family:"catalog",version:1,revision:0,title:"List",actions:["copy"],style:"standard",
        blocks:[{kind:"table",rows:[["选项","详情"],row]}],
        destinations:{source:"https://data.example/list",items:[""]}};
    assert.ok(validDynamicCard(card));
    row[1]+="x";
    assert.ok(!validDynamicCard(card));
    row.reverse();
    row[0]="x".repeat(301);
    assert.ok(!validDynamicCard(card));
});

test("catalogue keeps a bounded per-item share of long descriptions", async () => {
    const {validDynamicCard}=await import("../apps/web/dynamic-card.js");
    const row=["entry","x".repeat(1000)];
    const card={family:"catalog",version:1,revision:0,title:"List",actions:["copy"],style:"standard",
        blocks:Array.from({length:40},()=>({kind:"table",rows:[["选项","详情"],...Array(10).fill(row)]})),
        destinations:{source:"https://public.example/list",items:Array(400).fill("")}};
    assert.ok(validDynamicCard(card));
    row[1]+="x";
    assert.ok(!validDynamicCard(card));
});

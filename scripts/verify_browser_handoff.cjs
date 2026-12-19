// A local, synthetic gate. No account, filesystem page, form submission or external traffic.
'use strict';
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const assert=require('node:assert/strict');
const {interact}=require('../server/fairy/page_observer.cjs');

async function verify(){
  const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking']});
  try {
    for(const [label,gate,action] of [['登录可查看余票/票价去登录','login','resume'],['请先登录','login','resume'],['请完成验证','verification','cancel'],
        ['权限 permission required','permission','change'],['请先登录','login','unchanged'],['请先登录','login','article']]){
      const ctx=await browser.newContext({serviceWorkers:'block',permissions:[],acceptDownloads:false});
      const page=await ctx.newPage();
      const url='https://fixture.example/entry';
      await ctx.route('**/*',route=>route.request().url()===url ?
        route.fulfill({status:200,contentType:'text/html; charset=utf-8',body:
          '<title>展览</title><section>'+label+'</section><button>合成用户完成</button>'+
          '<script>document.querySelector("button").onclick=()=>{document.body.innerHTML='+
          JSON.stringify('<input type="email" value="private@example.test"><input value="甲馆"><input value="2027-04-02">'+
            '<article>甲馆展览 14:00 ¥90起</article><p>非结果内容</p>')+'}</script>'}) : route.abort());
      const network={};
      let called=0;
      const result=await interact(page,{url,visible:true,article:action==='article',methods:[]},network,async reason=>{
        called++;
        assert.equal(reason,gate);
        assert.equal(network.manual,true);
        if(action==='article') await page.setContent('<article>'+('公开活动说明'.repeat(20))+'</article><p>非结果内容</p>');
        if(action==='resume') await page.getByRole('button',{name:'合成用户完成'}).click();
        if(action==='change') await page.goto('about:blank');
        return action!=='cancel';
      });
      assert.equal(called,1);
      assert.equal(network.manual,false);
      assert(!JSON.stringify(result).includes('private@example'));
      assert(!JSON.stringify(result).includes('非结果内容'));
      if(action==='article') assert(result.attempts[0].excerpt.startsWith('公开活动说明'));
      else if(action==='resume'){
        assert.equal(result.attempts[0].key,'resume');
        assert(result.attempts[0].stable && result.attempts[0].rows.some(row=>row.includes('90')));
      }else assert(result.blocked && !result.attempts.length);
      await ctx.close();
      console.log(gate,action,'passed');
    }
  }finally {await browser.close();}
}
verify().catch(error=>{console.error(error);process.exitCode=1;});

const test = require('node:test');
const assert = require('node:assert/strict');
const {validPage, allowed, classify} = require('../server/fairy/douyin_browser.cjs');

test('browser confines main navigation to the exact public work', () => {
  const target = 'https://www.douyin.com/video/123';
  assert.equal(validPage(target), true);
  for (const bad of ['https://www.douyin.com/video/42',target+'?token=secret','https://www.douyin.com.example/video/123',
                     'https://127.0.0.1/video/123','file:///Users/example','https://user@www.douyin.com/video/123']) {
    assert.equal(allowed(bad, target, 'document', 'GET'), false);
  }
  assert.equal(allowed(target, target, 'document', 'GET'), true);
  assert.equal(allowed('https://v3.douyinvod.com/clip',target,'media','GET'), true);
  assert.equal(allowed('https://v3.douyinvod.com/clip',target,'media','POST'), false);
  assert.equal(allowed('https://www.douyin.com/like',target,'fetch','POST'), false);
  assert.equal(allowed('https://www.douyin.com/like',target,'fetch','GET'), false);
  assert.equal(allowed('https://example.com/code',target,'script','GET'), false);
});
test('verification and login block an apparent frame',()=>{
  assert.equal(classify('请完成安全验证',true),'verification');
  assert.equal(classify('请先登录',true),'login');
  assert.equal(classify('这里有普通标题',false),'no_visual');
  assert.equal(classify('这里有普通标题',true),'frame');
});

test('anonymous search is limited to a fixed Douyin topic and matching read-only results',()=>{
  const {searchPage,videoIDs} = require('../server/fairy/douyin_browser.cjs');
  const target = 'https://www.douyin.com/search/'+encodeURIComponent('自然科普')+'?type=video';
  assert.equal(typeof searchPage,'function');
  assert.ok(searchPage(target));
  assert.equal(searchPage(target+'&token=a'),false);
  assert.equal(searchPage('https://www.douyin.com/search/private?type=video'),false);
  const api='https://www.douyin.com/aweme/v1/web/search/item/?keyword='+encodeURIComponent('自然科普');
  assert.equal(allowed(api,target,'xhr','GET'),true);
  assert.equal(allowed(api+'&keyword=private',target,'xhr','GET'),false);
  assert.equal(allowed(api,target,'xhr','POST'),false);
  assert.equal(allowed('https://www.douyin.com/video/123',target,'document','GET'),false);
  assert.deepEqual(videoIDs(['/video/123?trace=test','https://www.douyin.com/video/123','/note/42',
    'https://evil.test/video/2','/video/456','/video/789','/video/900']),['123','456','789']);
});

test('playback must advance on the same visible video',()=>{
  const {advanced} = require('../server/fairy/douyin_browser.cjs');
  const first = {ready:true, large:true,visible:true,id:'123',seconds:1,paused:false};
  assert.equal(typeof advanced,'function');
  assert.ok(advanced(first,{...first,seconds:2},'123'));
  for(const change of [{visible:false},{id:'234'},{paused:true},{seconds:1},{seconds:120},{ready:false}])
    assert.equal(advanced(first,{...first,seconds:2,...change},'123'),false);
});

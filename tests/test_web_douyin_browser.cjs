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

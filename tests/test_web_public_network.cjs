'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {permitted,denied} = require('../server/fairy/public_network.cjs');
const home = new URL('https://foo.example/');

test('browser observes only anonymous HTTPS reads and denies mutations',()=>{
  for(const value of ['http://foo.example','https://user:pass@foo.example','https://foo.example:9443/',
      'https://localhost','https://127.0.0.1','https://[::1]','https://foo.example/payment','https://third.example/']) {
    assert.equal(permitted(new URL(value),home,'document','GET'),false,value);
  }
  for (const method of ['POST','DELETE','PATCH','PUT']) assert(!permitted(home,home,'document',method));
  assert(!permitted(new URL('/list',home),home,'xhr','POST','{"mutation":true}'));
  assert(!permitted(new URL('/query',home),home,'xhr','POST','{"action":"purchase"}'));
  assert(!permitted(new URL('https://other.example/list'),home,'xhr','GET'));
  assert(permitted(new URL('/query',home),home,'xhr','GET'));
  assert(permitted(new URL('https://assets.example/index.js'),home,'script','GET'));
});
test('the transport rejects local, reserved and fake DNS destinations',()=>{
  for (const ip of ['169.254.169.254','192.168.1.1','10.0.0.1','127.0.0.1','172.16.0.1',
    '198.18.0.2','224.0.0.1','0.0.0.0','255.255.255.255','100.64.0.1']) assert(denied.check(ip),ip);
  assert(!denied.check('8.8.8.8'));
});
test('a page cannot turn a read-like URL into a write using a JSON payload',()=>{
  assert(!permitted(new URL('/list',home),home,'fetch','POST','{"action":"update"}'));
});

test('visible session only allows passive public reads, without mutating verbs or document redirects',()=>{
  const {publicRead} = require('../server/fairy/public_network.cjs');
  const query = new URL('/api/search',home);
  assert(publicRead(query,home,'xhr','POST','application/json','{"date":"2030-04-01"}'));
  for(const sample of ['{"action":"update"}','{"order":{"buy":true}}','{"query":"mutation X"}','{']) {
    assert(!publicRead(query,home,'xhr','POST','application/json',sample));
  }
  assert(!publicRead(new URL('/api/submit',home),home,'xhr','POST','application/json','{}'));
  assert(!publicRead(query,home,'document','POST','application/json','{}'));
  assert(!publicRead(new URL('https://else.example/search'),home,'xhr','POST','application/json','{}'));
});

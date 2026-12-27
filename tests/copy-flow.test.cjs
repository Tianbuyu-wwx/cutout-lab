const test = require('node:test');
const assert = require('node:assert/strict');
const flow = require('../gui/static/copy-flow.js');

const pairs = [['名称','同名','复制'],['图片','a.png','上传'],['颜色','红','手选'],
               ['简介','','复制'],['科普','甲\n乙','复制'],['学名','Alpha beta','复制']];
const names = pairs.map(p=>p[0]);
const card = {kind:'鱼',museum:true,fields:pairs};
function memory(){
  const data = new Map();
  return {data,getItem:k=>data.get(k)??null,setItem:(k,v)=>data.set(k,v)};
}

test('paste, partial order, keep every unmatched field, never accept values or markup',()=>{
  const text=' 科普，学名\r\n名称 → 简介、图片\t颜色 ';
  assert.deepEqual(flow.parse(text,names).order,['科普','学名','名称','简介','图片','颜色']);
  assert.deepEqual(flow.parse('图片,科普',names).rest,['名称','颜色','简介','学名']);
  for(const input of ['','  ','名称 名称','名称:同名','<div>颜色</div>','名称；不认识','图片'+' '.repeat(512)])
    assert.throws(()=>flow.parse(input,names));
});
test('move in either direction with bounded indices and stable rest',()=>{
  for(let i=0;i<names.length;i++)for(let j=0;j<names.length;j++){
    const moved=flow.move(names,i,j);
    assert.equal(moved[j],names[i]);
    assert.deepEqual(moved.filter(k=>k!==names[i]),names.filter(k=>k!==names[i]));
  }
  assert.equal(flow.move(names,0,99),names);
  assert.equal(flow.move(names,-1,1),names);
});
test('legacy migration, scope isolation, previous order, concurrent writer',()=>{
  const store=memory(),reverse=names.slice().reverse();
  store.setItem('formOrder:鱼',JSON.stringify(reverse));
  const one=flow.profile(card,store);
  assert.deepEqual(one.order,reverse);
  flow.save(store,one,names,names);
  assert.throws(()=>flow.save(store,one,names,reverse));
  const second=flow.profile(card,store);
  assert.deepEqual(second.order,names);
  assert.deepEqual(second.previous,reverse);
  flow.save(store,second,names,second.previous);
  assert.deepEqual(flow.profile(card,store).order,reverse);
  assert.deepEqual(flow.profile({...card,kind:'昆虫'},store).order,names);
  assert.deepEqual(flow.profile({...card,fields:pairs.slice(0,4)},store).order,names.slice(0,4));
  assert.ok(!JSON.stringify([...store.data]).includes('Alpha'));
});
test('damaged, unavailable storage and invalid drafts never drop or duplicate fields',()=>{
  const store=memory();
  store.setItem('formOrder:鱼','{');
  assert.deepEqual(flow.profile(card,store).order,names);
  assert.throws(()=>flow.save(store,flow.profile(card,store),names,names.map(()=>'名称')));
  store.setItem=()=>{throw Error('disk')};
  assert.throws(()=>flow.save(store,flow.profile(card,store),names,names));
  store.getItem=()=>{throw Error('read')};
  assert.deepEqual(flow.profile(card,store).order,names);
  assert.throws(()=>flow.save(store,flow.profile(card,store),names,names));
});
test('never replay copied items on advance, skip is not completion, previous is explicit',()=>{
  const done=new Set(['颜色','科普']);
  const q=flow.queue(pairs,k=>done.has(k),false);
  assert.equal(q.total,4);
  assert.equal(q.left,2);
  assert.equal(q.current[0],'名称');
  q.skip();
  assert.equal(q.current[0],'学名');
  done.add('学名');q.success('学名');
  assert.equal(q.left,1);assert.equal(q.current,undefined);
  q.resume();assert.equal(q.current[0],'名称');
  done.add('名称');q.success('名称');
  assert.equal(q.left,0);q.back();assert.equal(q.current[0],'学名');
});
test('text-only mode never writes option references or uploads, mode switch retains work',()=>{
  const done=new Set();
  const q=flow.queue(pairs,k=>done.has(k),true);
  assert.equal(q.total,3);
  while(q.current){
    assert.equal(q.current[2],'复制');
    done.add(q.current[0]);q.success(q.current[0]);
  }
  const all=flow.queue(pairs,k=>done.has(k),false);
  assert.equal(all.left,1);
  assert.equal(all.current[0],'颜色');
});

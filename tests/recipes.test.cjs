'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {project}=require('../gui/static/recipes.js');
const template={size:[640,360],anchor:[100,90],regions:{icon:[80,70,180,170],title:[200,20,300,40]}};
test('same aspect ratio scales all fields without mutating the template',()=>{
  const result=project(template,[1280,720]);
  assert.deepEqual(result.regions,{icon:[160,140,360,340],title:[400,40,600,80]});
  assert.deepEqual(template.anchor,[100,90]);
});
test('shifted screens require a manual anchor and never clip a box',()=>{
  assert.throws(()=>project(template,[800,360]));
  const result=project(template,[800,360],[120,80]);
  assert.deepEqual(result.regions.icon,[100,60,200,160]);
  assert.deepEqual(result.regions.title,[220,10,320,30]);
  assert.throws(()=>project(template,[800,360],[0,0]));
  assert.throws(()=>project(template,[160,90]));
});

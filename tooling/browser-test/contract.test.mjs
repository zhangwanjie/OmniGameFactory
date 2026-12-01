import assert from 'node:assert/strict';
import test from 'node:test';
import { bodyInsideWorld } from './suite.mjs';

test('a zero-origin object at x=0 is valid when its actual body is inside',()=>{
  assert.equal(bodyInsideWorld({x:0,y:0,width:32,height:32,
    body_bounds:{left:0,right:32,top:0,bottom:32,width:32,height:32}}),true);
});
test('a centered object is checked by the same physical boundary',()=>{
  assert.equal(bodyInsideWorld({x:16,y:16,width:32,height:32,
    body_bounds:{left:0,right:32,top:0,bottom:32,width:32,height:32}}),true);
});
test('out-of-world or missing physics bodies cannot pass',()=>{
  assert.equal(bodyInsideWorld({body_bounds:{left:950,right:982,top:10,bottom:42,width:32,height:32}}),false);
  assert.equal(bodyInsideWorld({body_bounds:{left:0,right:32,top:NaN,bottom:32,width:32,height:32}}),false);
  assert.equal(bodyInsideWorld({x:480,y:320}),false);
});

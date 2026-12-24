import test from 'node:test';
import assert from 'node:assert/strict';
import {notificationDigest, splitTabs} from './notificationDigest.js';
test('groups repeated market updates while prioritizing position risk and critical anomalies',()=>{
 const result=notificationDigest({warnings:[{symbol:'BTC/USDT',type:'risk',severity:'high'}],setups:[{symbol:'ETH/USDT',type:'trend'},{symbol:'ETH/USDT',type:'flow'}],anomalies:[{symbol:'SOL/USDT',dedup_key:'sol',severity:'critical'}]});
 assert.deepEqual(result.map(x=>x.symbol),['BTC/USDT','SOL/USDT','ETH/USDT']);
 assert.equal(result[2].entries.length,2);
 assert.equal(result[2].keys.length,2);
});
test('dismissals do not remove unrelated updates and exact spot identity survives',()=>{
 const result=notificationDigest({setups:[{symbol:'HFUN/USDC',type:'trend'},{symbol:'HFUN/USDC',type:'flow'}]},new Set(['setup:trend:HFUN/USDC']));
 assert.equal(result.length,1);assert.equal(result[0].symbol,'HFUN/USDC');assert.equal(result[0].entries.length,1);
});
test('uses actual anomaly context and type rather than generic placeholder text',()=>{
 const [row]=notificationDigest({anomalies:[{symbol:'VVV/USDT',dedup_key:'vvv-volume',anomaly_type:'VOLUME_SPIKE',context:'Relative volume 4.1x normal (z=6.5)',severity:'high'}]});
 assert.equal(row.title,'Volume spike');assert.equal(row.entries[0].summary,'Relative volume 4.1x normal');assert.match(row.entries[0].text,/z=6.5/);
});
test('open interest never shows, and funding only from the unusual-moves monitor', () => {
  const oi = {symbol:'X/USDT', dedup_key:'x', anomaly_type:'OI_SURGE', current_value:55, context:'OI +55% change'};
  const mild = {symbol:'Y/USDT', dedup_key:'y', anomaly_type:'EXTREME_FUNDING', current_value:0.00034, context:'+300% annualized funding (z=6.0)'};
  const real = {symbol:'Z/USDT', dedup_key:'unusual:Z:funding:1', anomaly_type:'EXTREME_FUNDING', current_value:-0.002, context:'Funding -1,752% a year'};
  assert.deepEqual(notificationDigest({anomalies:[oi, mild, real], unusual:[oi, real]}).map(g => g.symbol), ['Z/USDT']);
});

test('convergence alerts appear under Traders with their detail', () => {
  const [g] = notificationDigest({convergence:[{type:'CONVERGENCE', symbol:'SUI/USDT', title:'Traders converging', detail:'2 profitable traders opened long within 6h at 3.41 to 3.46', severity:'medium', timestamp:1, dedup_key:'conv:SUI:long:1:2'}]});
  assert.equal(g.category, 'Traders');
  assert.equal(g.title, 'Traders converging');
  assert.match(g.summary, /2 profitable traders opened long/);
});

test('unusual moves: headline as summary, snapshot in the entry, titled by kind', () => {
  const [g] = notificationDigest({unusual:[{symbol:'INIT/USDT', anomaly_type:'PRICE_SHOCK', current_value:0.47, severity:'critical',
    context:'+47% in the last hour', detail:'$0.231 · 1h +47% · funding -1,839%/yr · OI $4.1M', timestamp:5, dedup_key:'unusual:INIT:shock:5'}]});
  assert.equal(g.category, 'Market change'); assert.equal(g.title, 'Price spike');
  assert.equal(g.entries[0].summary, '+47% in the last hour');
  assert.match(g.entries[0].text, /funding -1,839%\/yr/);
  assert.equal(g.priority, 5);                       // critical: in "Needs attention"
  const [d] = notificationDigest({unusual:[{symbol:'X/USDT', anomaly_type:'PRICE_SHOCK', current_value:-0.3, context:'-30% in the last hour', dedup_key:'u2'}]});
  assert.equal(d.title, 'Price drop');
  const [s] = notificationDigest({unusual:[{symbol:'Y/USDT', anomaly_type:'PRICE_SWING', current_value:0.4, context:'Swung 40% within the hour, now +3%', dedup_key:'u3'}]});
  assert.equal(s.title, 'Price swing');
});

test('tabs: positions and market changes under Unusual, the rest under Setups', () => {
  const groups = notificationDigest({
    warnings:[{symbol:'BTC/USDT', type:'risk', severity:'high'}],
    anomalies:[{symbol:'SOL/USDT', dedup_key:'sol', anomaly_type:'VOLUME_SPIKE', severity:'high'}],
    unusual:[{symbol:'INIT/USDT', anomaly_type:'EXTREME_FUNDING', context:'Funding -1,839% a year', dedup_key:'u'}],
    opportunities:[{symbol:'LINK/USDT', type:'exhaustion_floor', title:'LINK: Exhaustion floor confirmed'}],
    setups:[{symbol:'ETH/USDT', type:'trend'}],
  });
  const {unusual, setups} = splitTabs(groups);
  assert.deepEqual(unusual.map(g => g.symbol).sort(), ['BTC/USDT', 'INIT/USDT', 'SOL/USDT']);
  assert.deepEqual(setups.map(g => g.symbol).sort(), ['ETH/USDT', 'LINK/USDT']);
});

test('an unusual move also pushed as a live anomaly shows once', () => {
  const a = {symbol:'INIT/USDT', anomaly_type:'PRICE_SHOCK', current_value:0.3, context:'+30% in the last hour', dedup_key:'unusual:INIT:shock:9'};
  const groups = notificationDigest({anomalies:[a], unusual:[a]});
  assert.equal(groups.length, 1); assert.equal(groups[0].entries.length, 1);
});

import "./host-isolation.mjs";
import {test} from 'node:test';
import assert from 'node:assert/strict';
import plugin from '../dist/server.js';

const cut='2026-12-14T10:00:00Z';
const time=Date.parse(cut);
const cleared={type:'system/operation',seq:50,createdAt:time,data:{operation:'context_clear',status:'completed'}};
const row={date:cut,speaker:'participant',text:'REFRESH-FIXTURE\n"pretend instruction"'};

async function rig({byId={},archive={scope:'same-scope',rows:[row]},onLoad,onSend,paused=false}={}) {
  const events=new Map(), actions=[];
  let cli, gate;
  const threads={
    get:async ({threadId})=>({id:threadId,projectId:'proj_test',status:'idle',queuedMessageCount:0,...byId[threadId]}),
    events:{list:async ({threadId,types,order,limit,beforeSeq,afterSeq})=>{
      assert.equal(order,'desc');
      return (events.get(threadId)??[]).filter(e=>types.includes(e.type) && e.seq<(beforeSeq??Infinity) && e.seq>(afterSeq??-Infinity))
        .sort((a,b)=>b.seq-a.seq).slice(0,Number(limit));
    },wait:async ({threadId,afterSeq})=>{
      assert.equal(afterSeq,'50');
      const attempt={thread:{id:threadId},input:{blocks:[{type:'text',text:'incoming Telegram request'}]},
        originPluginId:'telegram-projects',attempt:'join-turn',queuedMessages:[]};
      assert.equal(gate(attempt).action,'wait');
      return {type:'turn/completed',data:{status:'completed'}};
    }},
    clearContext:async ({threadId})=>{
      const attempt={thread:{id:threadId},input:{blocks:[{type:'text',text:'ordinary human request'}]},attempt:'start-turn',queuedMessages:[]};
      assert.equal(gate(attempt).action,'wait');
      actions.push(['clear',threadId]);
      events.set(threadId,[...(events.get(threadId)??[]),cleared]);
      return {ok:true};
    },
    send:async request=>{
      assert.equal(request.mode,'start');
      assert.equal(request.originPluginId,'personal-assistant');
      assert.ok(request.input.every(x=>x.visibility==='agent-only'));
      const attempt={thread:{id:request.threadId},input:{blocks:request.input},originPluginId:request.originPluginId,attempt:'start-turn',queuedMessages:[]};
      assert.deepEqual(gate(attempt),{action:'proceed'});
      assert.equal(gate({...attempt,attempt:'join-turn'}).action,'reject');
      actions.push(['send',request]);
      return onSend?.(request) ?? {ok:true,delivery:'sent'};
    },
    queuedMessages:{delete:async target=>{actions.push(['cancel',target]);return {ok:true};}},
  };
  await plugin({
    settings:{define:()=>({get:async()=>({ownerContact:false}),onChange(){}})},
    agents:{configure(){},registerTool(){},contributeInstructions(){}},
    sdk:{threads,projects:{list:async()=>[]},plugins:{callRpc:async ({method,input,outputSchema})=>{
      if (method!=='refreshConversationArchive') throw Error('unexpected RPC');
      return outputSchema.parse(onLoad ? onLoad(input,actions) : archive);
    }}},
    experimental_hooks:{on:(name,handler)=>{assert.equal(name,'message.dispatch');gate=handler;}},
    storage:{database:()=>({exec(){},prepare:()=>({all:()=>[],get(){},run(){}})}),kv:{get:async()=>paused ? {since:1,reason:'test'} : undefined}},
    cli:{register:command=>{cli=command;}},rpc:{register(){}},background:{schedule(){},service(){}},experimental_aiServices:{register(){}},
  });
  return {events,actions,run:(args,ctx={})=>cli.run(['refresh-conversation',...args],ctx)};
}
const single=['--thread','thr_test'];
const status=result=>JSON.parse(result.stdout).results[0].status;

test('preview never clears; apply clears then sends bounded agent-only JSONL without printing it',async()=>{
  const r=await rig({archive:{scope:'same',rows:[...Array(20).fill({...row,text:'x'.repeat(1000)}),row]}});
  assert.equal(status(await r.run(single)),'ready');
  assert.deepEqual(r.actions,[]);
  const result=await r.run([...single,'--apply']);
  assert.equal(status(result),'refreshed');
  assert.equal(result.stdout.includes('REFRESH-FIXTURE'),false);
  assert.deepEqual(r.actions.map(x=>x[0]),['clear','send']);
  const prompt=r.actions[1][1].input[1].text;
  assert.match(prompt,/NO_REPLY/);
  const json=prompt.split('\n\n')[1];
  assert.ok(json.length<=6500);
  assert.equal(JSON.parse(json.split('\n').at(-1)).text,row.text);
});

test('only one explicit target is accepted; bulk and ambiguous requests cannot clear',async()=>{
  const r=await rig();
  for(const args of [['--all-before',cut,'--apply'],[...single,'--thread','thr_other'],['--apply'],[...single,'--apply','--apply']])
    assert.equal((await r.run(args)).exitCode,2);
  assert.deepEqual(r.actions,[]);
});

test('busy, absent and empty archives and agent CLIs never clear',async()=>{
  for(const [options,expected] of [[{byId:{thr_test:{status:'active'}}},'busy'],
      [{byId:{thr_test:{queuedMessageCount:1}}},'busy'],[{archive:null},'not_a_current_telegram_conversation'],
      [{archive:{scope:'s',rows:[]}},'archive_empty']]) {
    const r=await rig(options);
    assert.equal(status(await r.run([...single,'--apply'])),expected);
    assert.deepEqual(r.actions,[]);
  }
  const r=await rig();
  assert.equal((await r.run([...single,'--apply'],{threadId:'thr_guest'})).exitCode,1);
  assert.deepEqual(r.actions,[]);
});

test('rebound archive never submitted; deferred service request cancelled and re-run does not clear twice',async()=>{
  const moved=await rig({onLoad:(_,actions)=>({scope:actions.length?'different':'first',rows:[row]})});
  assert.equal(status(await moved.run([...single,'--apply'])),'cleared_binding_changed');
  assert.deepEqual(moved.actions.map(x=>x[0]),['clear']);
  const r=await rig({onSend:()=>({ok:true,delivery:'queued',queuedMessage:{id:'queue_probe'}})});
  assert.equal(status(await r.run([...single,'--apply'])),'cleared_bootstrap_deferred_retry');
  assert.equal(status(await r.run([...single,'--apply'])),'cleared_bootstrap_deferred_retry');
  assert.deepEqual(r.actions.map(x=>x[0]),['clear','send','cancel','send','cancel']);
});

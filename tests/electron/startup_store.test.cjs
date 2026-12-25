const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {tmpdir} = require('node:os');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {readAsset, createStartupStore} = require('../../jiuwenswarm/channels/desktop/electron/startup_store.cjs');
const {respond, startupErrorDetails} = require('../../jiuwenswarm/channels/desktop/electron/startup_surface.cjs');

const hash = value => createHash('sha256').update(value).digest('hex');
const source = 'assets/media/start.html';
const html = '<html>Intro</html>';
const owner = {id:'demo',activation:'a'.repeat(32)};
const media = {id:'clip',src:source,policy:'daily'};
const playback = {...owner,type:'playback',intent:'select',choice:'clip',enabled:true,sound:true};

function setup(t) {
  const directory = fs.mkdtempSync(path.join(tmpdir(),'webui-'));
  t.after(()=>fs.rmSync(directory,{recursive:true,force:true}));
  const root = 'extension_pkgs/demo/1.0.0';
  const filename = path.join(directory,root,source);
  fs.mkdirSync(path.dirname(filename),{recursive:true});
  fs.writeFileSync(filename,html);
  const pkg = {...owner,version:'1.0.0',hashes:{[source]:hash(html)},
    views:[{slot:'application.splash',splash:{maxDurationMs:5000,skippable:true},startup:[media]},
      {slot:'application.appearance'}]};
  function publish(packages) {
    const index = JSON.stringify({packages});
    const revision = hash(index);
    const indexUrl = '/webui/releases/'+revision+'/index.json';
    fs.mkdirSync(path.dirname(path.join(directory,indexUrl)),{recursive:true});
    fs.writeFileSync(path.join(directory,indexUrl),index);
    fs.writeFileSync(path.join(directory,'webui/current.json'),JSON.stringify({
      indexUrl,_desktopRoots:Object.fromEntries(packages.map(pkg=>[pkg.id,pkg.projected ?? 'extension_pkgs/'+pkg.id+'/'+pkg.version])),_desktopSession:'launch',
    }));
    return revision;
  }
  const revision=publish([pkg]);
  return {directory,filename,pkg,publish,revision,open:()=>createStartupStore(directory,'launch')};
}

test('playback selection, identity and package storage survive a new port independently',t=>{
  const {open,revision}=setup(t);
  const store=open();
  const identity={name:'Demo',splash:{kind:'html',src:source,layout:'viewport'}};
  store.update({...owner,type:'identity',revision,value:identity});
  store.update({...owner,type:'storage',method:'set',key:'mode',value:'"local"'});
  store.update(playback);
  const next=open();
  assert.equal(next.update({...owner,type:'storage',method:'get',key:'mode'}),'"local"');
  const plan=next.resolve(false);
  assert.equal(plan.play,true);
  assert.equal(next.resolve(true).play,false);
  assert.equal(setup(t).open().resolve(false).claim,false);
  next.complete(plan,'error');
  assert.equal(open().resolve(false).play,true);
  next.complete(plan,'skip');
  assert.equal(open().resolve(false).play,false);
  assert.deepEqual(open().resolve(false).identity,identity);
  next.update({...playback,choice:null});
  assert.equal(open().resolve(false).play,false);
});

test('unchanged desktop branding skips writes without skipping publication checks', t => {
  const { directory, open, revision, pkg, publish } = setup(t);
  const store = open();
  const commit = t.mock.method(fs, 'renameSync');
  const clear = { type: 'identity', revision, value: null };
  const brand = { ...owner, type: 'identity', revision, value: { name: 'Demo' } };
  assert.equal(store.update(clear), true);
  assert.equal(fs.existsSync(path.join(directory, 'desktop-startup/default/startup.json')), false);
  store.update(brand);
  store.update({ ...brand, value: { name: 'Demo' } });
  assert.equal(commit.mock.callCount(), 1);
  assert.throws(() => store.update({ ...brand, revision: 'stale' }), /publication changed/);
  const next = { ...pkg, activation: 'b'.repeat(32) };
  const updated = publish([next]);
  store.update({ ...brand, activation: next.activation, revision: updated });
  assert.equal(open().resolve(false).identity.name, 'Demo');
  assert.equal(commit.mock.callCount(), 2);
  store.update({ ...clear, revision: updated });
  store.update({ ...clear, revision: updated });
  assert.equal(commit.mock.callCount(), 3);
  assert.equal(open().resolve(false).identity, undefined);
});

test('revocation or replacement rejects late writes and old media',t=>{
  const {open,publish,pkg}=setup(t);
  const store=open();
  store.update(playback);
  publish([{...pkg,activation:'c'.repeat(32)}]);
  assert.equal(open().resolve(false).play,false);
  assert.throws(()=>store.update(playback),/no longer active/);
  publish([]);
  assert.equal(open().resolve(false).claim,false);
  assert.throws(()=>store.update(playback),/no longer active/);
});

test('the offline responder only returns verified package resources',async t=>{
  const {open,filename}=setup(t);
  const store=open();
  store.update(playback);
  const {pkg}=store.resolve(false);
  const request=new Request('https://media.invalid/'+source);
  const response=respond(pkg,request);
  assert.equal(await response.text(),html);
  assert.match(response.headers.get('content-security-policy'),/sandbox allow-scripts;/);
  assert.equal(respond(pkg,new Request('https://example.test/'+source)).status,403);
  assert.throws(()=>readAsset(pkg,'assets/../manifest.json'));
  fs.writeFileSync(filename,'changed');
  const log=t.mock.method(console,'error',()=>{});
  assert.equal(respond(pkg,request).status,404);
  const [,details]=log.mock.calls[0].arguments;
  assert.equal(details.stage,'read-asset');
  assert.equal(details.message,'Startup resource changed');
  assert.match(details.at[0],/^startup_store\.cjs:\d+:\d+$/);
  assert.ok(!JSON.stringify(details).includes(filename));
});

test('launch diagnostics identify the failed read without exposing a path or saved JSON',t=>{
  const {directory,open}=setup(t);
  const file=path.join(directory,'webui/current.json');
  fs.writeFileSync(file,'private-record');
  assert.throws(()=>open().resolve(false),error=>{
    const details=startupErrorDetails('resolve-launch',error);
    assert.equal(details.name,'SyntaxError');
    assert.ok(details.at.some(frame=>frame.startsWith('startup_store.cjs:')));
    assert.doesNotMatch(JSON.stringify(details),/private-record/);
    return true;
  });
  const io=Object.assign(new Error('EIO: read '+file),{code:'EIO',syscall:'read',path:file});
  assert.deepEqual(startupErrorDetails('resolve-launch',io),{
    stage:'resolve-launch',name:'Error',code:'EIO',syscall:'read',
  });
});

test('a non-owner cannot supply external media or names of arbitrary files',t=>{
  const {open,revision}=setup(t);
  const store=open();
  assert.throws(()=>store.update({...playback,choice:'unknown'}));
  assert.throws(()=>store.update({...owner,type:'identity',revision,value:{logo:'file:///private'}}));
});

test('migrated preferences survive a port change and deletion cannot revive another origin copy',t=>{
  const {open}=setup(t);
  const get=(legacy)=>open().update({...owner,type:'storage',method:'get',key:'density',legacy});
  assert.equal(get('"compact"'),'"compact"');
  assert.equal(get(undefined),'"compact"');
  assert.equal(get('"older"'),'"compact"');
  open().update({...owner,type:'storage',method:'delete',key:'density'});
  assert.equal(get('"stale"'),null);
});

test('the first launch uses the shell, then a saved waiting screen follows its active package', t => {
  const {open, revision, publish} = setup(t);
  assert.equal(open().resolve(false).src, undefined);
  const splash = {kind:'html', src:source};
  open().update({...owner, type:'identity', revision, value:{name:'', splash}});
  const plan = open().resolve(false);
  assert.equal(plan.identity.name, '');
  assert.equal(plan.play, false);
  assert.equal(plan.src, source);
  assert.equal(readAsset(plan.pkg, plan.src).toString(), html);
  assert.equal(open().resolve(true).src, undefined);
  publish([]);
  assert.equal(open().resolve(false).src, undefined);
});

test('two providers cannot overwrite manual selections on restore, including volume, policy and mute differences', t => {
  const { directory, publish, pkg, open } = setup(t);
  const other = {...pkg, id:'other',activation:'b'.repeat(32)};
  fs.mkdirSync(path.join(directory,'extension_pkgs/other/1.0.0'),{recursive:true});
  publish([other,pkg]);
  const manual = {...playback, volume:.5, policy:'daily'};
  const restore = {...manual,intent:'restore'};
  const challenger = {...restore,id:other.id,activation:other.activation};
  const store=open();
  assert.equal(store.update(manual),true);
  assert.equal(store.update(challenger),false);
  assert.equal(store.update(restore),true);
  for(const change of [{volume:1},{sound:false},{policy:'version'},{enabled:false},{choice:null}]){
    assert.equal(store.update({...restore,...change}),false);
  }
  assert.equal(open().resolve(false).volume,.5);
  assert.equal(store.update({...challenger,intent:'select',enabled:false}),true);
  assert.equal(open().resolve(false).play,false);
  assert.equal(open().resolve(false).claim,true);
  assert.equal(open().selection().id,'other');
  assert.equal(store.update({...manual,choice:null}),false);
  assert.equal(store.update({...challenger,intent:'select',choice:null}),true);
  assert.equal(open().resolve(false).claim,false);
  assert.equal(open().selection().choice,null);
  publish([pkg]);
  assert.equal(open().selection(),null);
  assert.equal(store.update(restore),true);
});

test('missing unrelated roots are lazy, projected assets verify their own digest and invalid roots never escape',t=>{
  const {directory,publish,pkg,open}=setup(t);
  const store=open();
  const other={...pkg,id:'missing',activation:'b'.repeat(32)};
  publish([other,pkg]);
  store.update(playback);
  assert.equal(readAsset(store.resolve(false).pkg,source).toString(),html);
  assert.throws(()=>store.update({...playback,id:other.id,activation:other.activation}),/no longer active/);
  const projected='webui/desktop-assets/'+pkg.activation;
  const filename=path.join(directory,projected,source);
  fs.mkdirSync(path.dirname(filename),{recursive:true});
  fs.writeFileSync(filename,html);
  publish([{...pkg,projected}]);
  assert.equal(readAsset(store.resolve(false).pkg,source).toString(),html);
  fs.writeFileSync(filename,'stale');
  assert.throws(()=>readAsset(store.resolve(false).pkg,source),/changed/);
  for(const invalid of ['/tmp','../other','extension_pkgs/other/1.0.0','webui/desktop-assets/'+other.activation]){
    publish([{...pkg,projected:invalid}]);
    assert.throws(()=>store.resolve(false),/Invalid managed/);
  }
});

test('EIO and malformed documents never become an empty store',t=>{
  const {directory,open}=setup(t);
  const store=open();
  const item={...owner,type:'storage',method:'set',key:'saved',value:'"first"'};
  store.update(item);
  store.update(playback);
  const directoryPath=path.join(fs.realpathSync(directory),'desktop-startup/default');
  const file=path.join(directoryPath,hash(owner.id)+'.json');
  const state=path.join(directoryPath,'startup.json');
  const originals=[fs.readFileSync(file),fs.readFileSync(state)];
  const read=fs.readFileSync;
  const fault=t.mock.method(fs,'readFileSync',function(filename,...args){
    if(filename===file || filename===state) throw Object.assign(new Error('EIO'),{code:'EIO'});
    return read.call(this,filename,...args);
  });
  assert.throws(()=>store.update({...item,method:'get'}),/EIO/);
  assert.throws(()=>store.update({...item,key:'second'}),/EIO/);
  assert.throws(()=>store.update({...playback,enabled:false}),/EIO/);
  fault.mock.restore();
  assert.deepEqual([fs.readFileSync(file),fs.readFileSync(state)],originals);
  for(const invalid of ['{','null','{"broken":1}']){
    fs.writeFileSync(file,invalid);
    fs.writeFileSync(state,invalid);
    assert.throws(()=>store.update({...item,key:'second'}));
    assert.throws(()=>store.update(playback));
    assert.equal(fs.readFileSync(file,'utf8'),invalid);
    assert.equal(fs.readFileSync(state,'utf8'),invalid);
  }
});

test('failed rename cannot leak a pending change into a later independent commit',t=>{
  const {open,revision}=setup(t);
  const store=open();
  const identity={...owner,type:'identity',revision,value:{name:'Original'}};
  const saved={...owner,type:'storage',method:'set',key:'saved',value:'"first"'};
  store.update(playback);
  store.update(identity);
  store.update(saved);
  const plan=store.resolve(false);
  const fault=t.mock.method(fs,'renameSync',()=>{throw new Error('rename failure');});
  for(const operation of [
    ()=>store.update({...playback,enabled:false}),()=>store.update({...identity,value:null}),
    ()=>store.update({...saved,method:'delete'}),()=>store.update({...saved,key:'new',method:'get',legacy:'"legacy"'}),
    ()=>store.complete(plan,'complete'),
  ])assert.throws(operation,/rename failure/);
  fault.mock.restore();
  store.update({...saved,key:'unrelated'});
  assert.equal(store.update({...saved,method:'get'}),'"first"');
  assert.equal(store.update({...saved,method:'get',key:'new'}),null);
  store.update(identity);
  assert.equal(open().resolve(false).play,true);
  store.update({...playback,enabled:false});
  assert.equal(open().resolve(false).identity.name,'Original');
});

test('identity names count Unicode code points and reject invalid text before commit',t=>{
  const {open,revision}=setup(t);
  const store=open();
  const put=name=>store.update({...owner,type:'identity',revision,value:{name}});
  for(const name of ['', '🌲'.repeat(17),'🌲'.repeat(32)]){
    assert.equal(put(name),true);
    assert.equal(open().resolve(false).identity.name,name);
  }
  for(const invalid of [null,'🌲'.repeat(33),'embedded\nline','bad\u2028line'])assert.throws(()=>put(invalid));
  assert.equal(open().resolve(false).identity.name,'🌲'.repeat(32));
});

test('settings and text-only branding use the published activation without any offline source',t=>{
  const {directory,publish,pkg,open}=setup(t);
  const revision=publish([{...pkg,views:[],appearance:{identity:{name:'Text'}}}]);
  const pointer=path.join(directory,'webui/current.json');
  const current=JSON.parse(fs.readFileSync(pointer));
  current._desktopRoots={};
  fs.writeFileSync(pointer,JSON.stringify(current));
  const store=open();
  const item={...owner,type:'storage',key:'display',method:'set',value:'"compact"'};
  store.update(item);
  assert.equal(store.update({...item,method:'get'}),'"compact"');
  assert.throws(()=>store.update({...item,activation:'c'.repeat(32)}),/no longer active/);
  assert.throws(()=>createStartupStore(directory,'stale').update(item),/publication/);
  store.update({...owner,type:'identity',revision,value:{name:'Text'}});
  assert.equal(store.resolve(false).identity.name,'Text');
  assert.throws(()=>store.update({...owner,type:'identity',revision,value:{logo:source}}),/Invalid managed/);
  assert.equal(store.resolve(false).identity.name,'Text');
});

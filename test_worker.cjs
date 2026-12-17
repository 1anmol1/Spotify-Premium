// Optional offline test. No network or browser.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const events = {};
const origin = "https://test.invalid";
let precache;
const context = {
  self:{location:{origin}, clients:{claim(){}}, skipWaiting(){}, addEventListener:(k,f)=>events[k]=f},
  URL, caches:{
    open:async()=>({addAll:async urls=>{precache=urls;}}),
    match:async key=>key, keys:async()=>[]
  },
  fetch:async()=>{throw Error("offline");}
};
vm.runInNewContext(fs.readFileSync(__dirname+"/web/sw.js","utf8"),context);
async function run(){
  let job;
  events.install({waitUntil:p=>job=p});
  await job;
  assert.equal(precache.length,8);
  for(const path of precache){
    assert.ok(fs.existsSync(__dirname+"/web"+path));
    assert.match(path,/^\/[\w.-]+\.(html|png|webmanifest|js|css)$/);
  }
  assert.ok(!precache.includes("/"));
  for(const [method,path,expected] of [
    ["GET","/","/offline.html"],["POST","/transfer"],["POST","/erase"],["POST","/login"],
    ["GET","/callback?code=fake"],["GET","/.env"],["GET","/?code=fake"],["GET","https://accounts.spotify.com/authorize"]
  ]){
    let reply;
    events.fetch({request:{method,url:new URL(path,origin).href,mode:"navigate"},respondWith:p=>reply=p});
    assert.equal(await reply,expected);
  }
  console.log("Public asset list, offline fallback, callback and mutation bypass passed");
}
run().catch(e=>{console.error(e);process.exitCode=1;});

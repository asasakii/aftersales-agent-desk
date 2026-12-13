// 只向本机临时容器发送 HTTP 请求。固定到达时间，不因响应变慢而降低计划速率。
const http = require("node:http");
const {performance} = require("node:perf_hooks");
const {randomUUID} = require("node:crypto");
const fs = require("node:fs");
const {tokens, port, campaign, sku, rate, total, limit} = JSON.parse(fs.readFileSync(0, "utf8"));
const agent = new http.Agent({keepAlive:true, maxSockets:limit});
const body = JSON.stringify({sku});
const keys = tokens.map(() => randomUUID());
const samples = [];
let pos=0, inflight=0, peak=0, skipped=0;
const start=performance.now();

// 每十次中九个新用户，第十次重发本组第一位的相同购买键。
function send(i, due) {
    const user = Math.floor(i/10)*9 + (i%10 === 9 ? 0 : i%10);
    const sent=performance.now()-start;
    if (inflight>=limit) {skipped++; return;}
    peak=Math.max(peak,++inflight);
    let done=false;
    const req=http.request({
        hostname:"127.0.0.1", port, agent, method:"POST",
        path:"/api/v1/flash-sales/"+campaign+"/purchases",
        headers:{"content-type":"application/json","authorization":"Bearer "+tokens[user],
            "idempotency-key":keys[user],"content-length":Buffer.byteLength(body)}
    }, res=>{
        let data="";
        res.on("data",chunk=>data+=chunk);
        res.on("error",()=>finish(0,"read_error"));
        res.on("end",()=>{
            try {
                const d=JSON.parse(data);
                finish(res.statusCode,d.detail||d.status,d.request_id);
            } catch {finish(res.statusCode,"bad_json");}
        });
    });
    const timer=setTimeout(()=>req.destroy(new Error("deadline")),5000);
    // 每次请求只结算一次。输出匿名序号，不输出令牌。
    function finish(code,status,id) {
        if(done)return;
        done=true;
        clearTimeout(timer);
        const end=performance.now()-start;
        samples.push([i,user,keys[user],sent,due,end,code,status,id]);
        inflight--;
        if(pos===total && !inflight) close();
    }
    req.on("error",e=>finish(0,e.code||e.message));
    req.end(body);
}
function close(){
    agent.destroy();
    console.log(JSON.stringify({samples,peak,skipped,startEpoch:performance.timeOrigin+start}));
}
function tick(){
    const now=performance.now()-start;
    while(pos<total && pos*1000/rate<=now){
        const i=pos++;
        send(i,i*1000/rate);
    }
    if(pos<total)setTimeout(tick,Math.max(0,pos*1000/rate-(performance.now()-start)));
    else if(!inflight)close();
}
tick();

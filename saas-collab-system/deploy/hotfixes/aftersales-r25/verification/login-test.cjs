const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm')
const {parse,compileScript,compileTemplate}=require(process.env.R19_FRONTEND+'/node_modules/@vue/compiler-sfc')
const s=fs.readFileSync(__dirname+'/Login.vue','utf8')
const {descriptor,errors}=parse(s)
assert.deepEqual(errors,[])
compileScript(descriptor,{id:'login'})
assert.deepEqual(compileTemplate({id:'login',source:descriptor.template.content,filename:'Login.vue'}).errors,[])
assert(!s.includes('@keyup.enter="handleLogin"')&&s.includes('@submit.prevent="handleLogin"'))
let valid=false,fail=true,calls=0,nav=0
const ctx={completingFeishu:{value:false},disposed:false,formRef:{value:{validate:async()=>valid}},form:{},auth:{login:async()=>{calls++;if(fail)throw Error('offline');return {success:true}}},ElMessage:{success(){}},route:{query:{}},safeLocalRedirect:()=>'/home',takeApprovalReturn(){},router:{replace:async()=>nav++}}
vm.runInNewContext(s.match(/let loginPending[\s\S]*?\n}/)[0],ctx)
;(async()=>{
await ctx.handleLogin();assert.equal(calls,0);valid=true
await assert.rejects(ctx.handleLogin(),/offline/);fail=false
await Promise.all([ctx.handleLogin(),ctx.handleLogin()])
assert.equal(calls,2);assert.equal(nav,1)
console.log('login compile, invalid, retry and duplicate guard passed')
})()

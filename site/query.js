// One instance per execution. Terminating the worker releases the entire database.
self.onmessage=async({data:sql})=>{
 if(!/^select\b/i.test(sql))return postMessage({error:'Start with SELECT. The projects table has id, name and stars columns.'});
 const input=new TextEncoder().encode(sql);
 if(input.length>4096)return postMessage({error:'Keep the query under 4 KB.'});
 let ex;
 try{
  const res=await fetch('query.wasm');
  if(!res.ok)throw Error('fetch');
  const {instance}=await WebAssembly.instantiate(await res.arrayBuffer(),{});
  ex=instance.exports;
  const ptr=ex.blood_alloc(input.length,16),out=ex.blood_alloc(65536,16);
  new Uint8Array(ex.memory.buffer,ptr,input.length).set(input);
  const n=ex.flow_query(ptr,input.length,out,65536);
  if(n<0)return postMessage({error:n===-3?'Result exceeds 64 KB. Add a LIMIT.':'Could not execute this query. Check the SQL syntax and column names in Schema.'});
  postMessage(JSON.parse(new TextDecoder().decode(new Uint8Array(ex.memory.buffer,out,n))))
 }catch{postMessage({system:!ex,error:ex?'Query stopped. Try a simpler SELECT.':'Cannot start WebAssembly. Check your connection and reload.'})}
}

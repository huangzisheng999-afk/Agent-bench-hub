/* Icons are a view of installed clients, never evidence of an installation. */
(() => {
  const inert=document.createElement('template').content.ownerDocument;
  let lookup = new Map(), signature = '', revision = 0;
  const normalize = id => String(id || '').toLowerCase().trim().replace(/[\s_]+/g,'-');
  function update(entries) {
    const next=JSON.stringify(entries);
    if (!entries || signature===next) return false;
    signature=next;
    revision++;
    lookup=new Map();
    for (const [key,m] of Object.entries(entries)) {
      if (!/^[a-z0-9-]+$/.test(key)) continue;
      for (const id of [key,m.label,...m.aliases]) lookup.set(normalize(id),{...m,key});
    }
    return true;
  }
  function resolve(id) {
    const key=normalize(id);
    return lookup.get(key) || lookup.get(key.replace(/-(cli|desktop)$/,''));
  }
  function image(id,channel='auto',cls='brand-inline') {
    const item=resolve(id);
    if (!item) return null;
    if (channel==='auto') channel=item.desktopLogo?'desktop':'cli';
    if (!['desktop','cli'].includes(channel) || !item[channel+'Logo']) return null;
    const img=inert.createElement('img');
    img.className=cls+' bench-brand';
    img.alt=''; img.draggable=false;
    img.dataset.brand=item.key;
    img.dataset.channel=channel;
    img.title=item.label+(channel==='cli'?' CLI':' · 桌面版');
    img.src='/api/agent-logo/'+item.key+'.png?channel='+channel;
    return img;
  }
  function html(...args) {return image(...args)?.outerHTML || '';}
  function option(id,value) {
    if (id==='fp-cli-select' || id==='fp-id-cli-select') return image(value,'cli');
    if (id==='fp-desk-client') return image(value,'desktop');
    if (id==='scope-select') {
      const [scope,key]=value.split(':');
      return image(key,scope==='agent'?'cli':'auto');
    }
    return null;
  }
  // A refresh may remove an installation before an in-flight image finishes.
  document.addEventListener('error',e=>{
    if (e.target.matches?.('img.bench-brand')) e.target.remove();
  },true);
  window.BenchIcons={update,resolve,image,html,option,get revision(){return revision;}};
})();

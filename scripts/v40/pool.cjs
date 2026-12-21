// Independent examiner. Not imported by Fairy. Freeze public evidence before sampling.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const {install,proxy}=require('../../server/fairy/public_network.cjs');
const all=process.argv[2]==='whole', paired=all && process.argv[3]==='--paired';
const catalogues=all?[
 ['https://docs.python.org/3/library/', 'array.html statistics.html fractions.html decimal.html turtle.html sysconfig.html errno.html copy.html dis.html ssl.html zipfile.html logging.handlers.html shutil.html tempfile.html'],
 ['https://www.w3schools.com/css/','css_display_visibility.asp css_positioning.asp css_align.asp css_colors.asp css_border.asp css_units.asp css_dimension.asp css_float.asp css_font.asp css_outline.asp'],
 ['https://ftp.gnu.org/gnu/', 'make hello gzip bash tar emacs grep sed bison'],
 ['https://downloads.apache.org/', 'ant apr arrow avro commons derby httpd kafka tomcat'],
 ['https://mirrors.edge.kernel.org/pub/', 'linux linux/kernel linux/utils linux/kernel/v6.x software scm'],
 ['https://www.iana.org/assignments/', 'http-fields http-parameters http-upgrade-tokens websocket wsdl-media-types uri-schemes dns-sec-alg-numbers'],
]:process.argv[2]==='reserve'?[
 ['https://docs.python.org/3/library/', 'csv.html functions.html exceptions.html random.html hashlib.html ipaddress.html http.html pickle.html itertools.html functools.html subprocess.html ast.html calendar.html'],
 ['https://www.w3schools.com/html/','html_symbols.asp html_form_elements.asp html_form_input_types.asp html_headings.asp html_paragraphs.asp html_attributes.asp html_iframe.asp html_images.asp html_formatting.asp'],
 ['https://ftp.debian.org/debian/pool/main/','a b c d e f g h i j k l'],
 ['https://ftp.osuosl.org/pub/','debian/dists ubuntu/dists ubuntu/pool linuxmint debian/pool opensuse/distribution fedora/linux debian-cd/current'],
 ['https://deb.debian.org/debian/','dists dists/stable dists/unstable dists/testing pool indices project tools doc'],
 ['https://en.wikipedia.org/wiki/', 'List_of_countries_and_dependencies_by_area List_of_national_capitals List_of_largest_cities List_of_most_visited_museums List_of_languages_by_total_number_of_speakers List_of_dwarf_planets']
]:process.argv[2]==='extra'?[
 ['https://docs.python.org/3/library/', 'math.html string.html pathlib.html sys.html asyncio.html sqlite3.html operator.html logging.html os.html datetime.html time.html re.html struct.html glob.html io.html'],
 ['https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status/','200 302 404 403 429 503'],
 ['https://en.wikipedia.org/wiki/', 'List_of_chemical_elements List_of_Solar_System_objects_by_size List_of_mountains_by_elevation List_of_rivers_by_length List_of_countries_by_population_in_1900'],
 ['https://mirrors.kernel.org/','debian ubuntu archlinux fedora opensuse gentoo centos'],
 ['https://ftp.debian.org/debian/','dists pool pool/main indices project tools doc'],
 ['https://ftp.osuosl.org/pub/','almalinux archlinux gentoo-releases slackware videolan opensource debian-cd centos-stream'],
 ['https://mirror.csclub.uwaterloo.ca/','ubuntu debian gnu apache gentoo freebsd kernel linuxmint'],
 ['https://www.w3schools.com/html/','html_tables.asp html_lists.asp html_forms.asp html_entities.asp html_colors.asp html_head.asp']
]:[
 ['https://ftp.gnu.org/gnu/', 'bash gawk gzip tar grep sed make gcc findutils coreutils gdb nano emacs wget bison diffutils binutils gettext'],
 ['https://archive.apache.org/dist/', 'ant tomcat maven httpd spark kafka lucene zookeeper hadoop commons flink derby storm camel thrift poi jmeter'],
 ['https://ftp.osuosl.org/pub/', 'apache debian centos ubuntu opensuse gentoo fedora linux'],
 ['https://deb.debian.org/debian/pool/main/', 'b c d e f g h i j k l m n o p q r s t'],
 ['https://mirrors.edge.kernel.org/pub/', 'linux linux/kernel linux/utils linux/libs software scm tools'],
 ['https://releases.ubuntu.com/', '20.04 22.04 24.04 25.10 26.04'],
 ['https://www.iana.org/assignments/', 'http-status-codes media-types dns-parameters protocol-numbers character-sets tls-parameters tcp-parameters address-family-numbers ipv6-parameters http-methods'],
 ['https://www.python.org/ftp/python/', '3.10.1 3.11.1 3.12.1 3.13.1 3.14.1']
];
async function sample(browser,url){
 const network=browser.network;
 const ctx=await browser.newContext({serviceWorkers:'block',acceptDownloads:false,permissions:[]});
 try{
  const page=await ctx.newPage();
  const documents=new Set([url]);
  await install(ctx,page,new URL(url),documents,network,false);
  if(!(await page.goto(url,{waitUntil:'domcontentloaded',timeout:7500}))?.ok())return;
  const item=await page.evaluate(whole=>{
   const clean=v=>v.innerText.trim().replace(/\s+/g,' ');
   const title=document.title.trim();
   if(whole){
    const tables=Array.from(document.getElementsByTagName('table'),t=>Array.from(t.rows)
      .filter(r=>r.getClientRects().length&&r.checkVisibility()&&Array.from(r.cells).some(c=>c.tagName==='TD'))
      .map(r=>Array.from(r.cells).filter(c=>c.getClientRects().length).map(clean).filter(Boolean)))
      .sort((a,b)=>b.length-a.length);
    if(title && title.length<=145 && tables[0]?.length>=2)return {query:title, expected:tables[0],tables:tables.length};
    return;
   }
   const rows=[...document.querySelectorAll('table')].map(t=>[...t.rows]
    .filter(r=>r.checkVisibility() && r.querySelector('td') && r.cells.length>=2)
    .map(r=>[...r.cells].map(clean).filter(Boolean))
    .filter(r=>r.length>1 && !/parent directory|^name$/i.test(r[0]) && r[0].length<95 && r[1].length<90))
    .sort((a,b)=>b.length-a.length)[0];
   if(rows?.length>=2&&title && title.length<145)return {query:title,expected:rows.slice(0,2).map(r=>r.slice(0,2))};
  },all);
  if(item && paired){
   const reader=require('../../server/fairy/page_observer.cjs');
   const data=await reader.discover(page,{query:item.query,price:false},reader.snapshot,documents);
   if(process.argv[4]==='--cards'){
    // Pass the examiner and reader outputs separately to the actual card evaluator.
    // Do not let the expected values enter discovery or the user's state.
    console.log(JSON.stringify({item:{...item,url},response:{catalogue:data,diagnosis:data.diagnosis}}));
    return;
   }
   const fields=data.rows||[];
   const norm=x=>x.trim().replace(/\s+/g,' ');
   let same=0;
   for(const [i,expected] of item.expected.entries()){
    const row=fields[i];
    if(!row||norm(row.label)!==expected[0])continue;
    const values=row.detail.split('\n').map(norm);
    if(values.length===expected.length-1 && values.every((v,j)=>v===expected[j+1]||v.endsWith(' '+expected[j+1])))same++;
   }
   console.log(JSON.stringify({url,same,count:item.expected.length,read:fields.length,
    passed:same===fields.length&&same===item.expected.length,hasProof:!!data.tableProof}));
  }else if(item)console.log(JSON.stringify({url,...item}));
 }catch{}finally{await ctx.close()}
}
(async()=>{
 const network=await proxy();
 const b=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true,
  args:['--disable-background-networking','--disable-quic','--proxy-server='+network.address,'--proxy-bypass-list=<-loopback>']});
 b.network=network;
 try{
  if(paired || (all && process.argv[3]==='--recheck')){
   const source=require('node:fs').readFileSync(0,'utf8').trim().split('\n').map(JSON.parse);
   const groups=new Map();
   for(const {url} of source){
    const origin=new URL(url).origin;
    if(!groups.has(origin))groups.set(origin,[]);
    groups.get(origin).push(url);
   }
   await Promise.all([...groups.values()].map(async urls=>{
    for(const url of urls){
     await sample(b,url);
     await new Promise(r=>setTimeout(r,700));
    }
   }));
   return;
  }
  await Promise.all(catalogues.map(async([root,dirs])=>{
   for(const dir of dirs.split(' ')){
    await sample(b,root+dir+(root.includes('assignments')?'/'+dir+'.xhtml':(/html$|asp$/.test(dir)||root.includes('/wiki/')||root.includes('/Status/')?'':'/')));
    await new Promise(r=>setTimeout(r,500));
   }
  }))
 }finally{network.close();await b.close()}
})()

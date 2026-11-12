// Static candidates only. This does not claim dynamic responses, reports or browser layout are verified.
const fs=require('node:fs'),path=require('node:path');
process.chdir(path.resolve(__dirname,'..'));
const parser=require('@babel/parser'), traverse=require('@babel/traverse').default;
const read=p=>JSON.parse(fs.readFileSync(p,'utf8'));
const catalog={...read('src/i18n/ui-core.json'),...read('src/i18n/ui-domain.json'),...read('src/i18n/ui-verifications.json'),...read('src/i18n/ui-operations-overview.json'),...read('src/i18n/ui-first-attendance.json'),...read('src/i18n/ui-automation.json'),...read('src/i18n/ui-clock-corrections.json'),...read('src/i18n/ui-staff.json'),...read('src/i18n/ui-office.json')};
// Worker, site and shared pages and components: all four languages. Everything else (the office / back-office pages) needs Chinese + German only (owner decision 2026-11-12).
const FOUR_LANGUAGE_FILES=new Set(["src/components/Assistant.jsx", "src/components/BadgeCards.jsx", "src/components/CameraScanButton.jsx", "src/components/FirstAttendanceCases.jsx", "src/components/Flow.jsx", "src/components/InstallApp.jsx", "src/components/Modal.jsx", "src/components/ProcessGuide.jsx", "src/components/QrClock.jsx", "src/components/layout/Header.jsx", "src/components/layout/Sidebar.jsx", "src/components/viz/index.jsx", "src/context/LangContext.jsx", "src/pages/AppCenter.jsx", "src/pages/AuditLogs.jsx", "src/pages/AutomationCenter.jsx", "src/pages/Clock.jsx", "src/pages/Dashboard.jsx", "src/pages/Landing.jsx", "src/pages/LiveBoard.jsx", "src/pages/Messages.jsx", "src/pages/MyJobs.jsx", "src/pages/MyPayslips.jsx", "src/pages/MyWorkTime.jsx", "src/pages/SiteTablet.jsx", "src/pages/Verifications.jsx", "src/pages/WorkStats.jsx", "src/pages/WorkerMobilePortal.jsx", "src/services/api.js"]);
const CJK=/[\u3400-\u9fff]/;const required=file=>FOUR_LANGUAGE_FILES.has(file)?['en','de','ar']:['de'];
const findings=[];const byFile={};
function files(dir){return fs.readdirSync(dir,{withFileTypes:true}).flatMap(d=>d.isDirectory()?files(path.join(dir,d.name)):/\.(jsx|js)$/.test(d.name)?[path.join(dir,d.name)]:[]);}
for(const file of files('src').filter(p=>!p.includes('/i18n/'))){
 const src=fs.readFileSync(file,'utf8');const ast=parser.parse(src,{sourceType:'module',plugins:['jsx']});const candidates=new Map();
 const add=(text,n,kind)=>{text=text.replace(/\s+/g,' ').trim();if(CJK.test(text))candidates.set(text,{line:n.loc.start.line,kind});};
 traverse(ast,{
  JSXText(p){add(p.node.value,p.node,'jsx');},
  JSXAttribute(p){if(['title','placeholder','aria-label','label'].includes(p.node.name.name)&&p.node.value?.type==='StringLiteral')add(p.node.value.value,p.node,'attribute');},
  StringLiteral(p){
   if(p.parent.type==='CallExpression' && ['ui','uiText','toast','setError','setNotice','confirm','alert'].includes(p.parent.callee.name||p.parent.callee.property?.name))add(p.node.value,p.node,'message');
   else if(p.parent.type==='ConditionalExpression')add(p.node.value,p.node,'conditional');
  },
 });
 let missing=0;
 for(const [text,info] of candidates){const absent=required(file).filter(l=>!catalog[text]?.[l]);if(absent.length){missing++;findings.push({file,...info,source:text,missing:absent});}}
 if(candidates.size)byFile[file]={candidates:candidates.size,missing};
}
const report={scope:'Static JSX text, visible attributes, message calls and conditional literals; worker / site / shared files need en + de + ar, office files de only. Lower bound; excludes dynamic payloads, PDFs, emails, WMS and browser validation.',catalog_sources:Object.keys(catalog).length,files:Object.keys(byFile).length,candidates:Object.values(byFile).reduce((a,b)=>a+b.candidates,0),missing_candidates:findings.length,by_file:byFile,findings_are_sample:true,sample_limit:30,findings:findings.slice(0,30)};
fs.mkdirSync('../docs',{recursive:true});fs.writeFileSync('../docs/localization-audit.json',JSON.stringify(report,null,2)+'\n');
console.log(JSON.stringify({sources:report.catalog_sources,files:report.files,candidates:report.candidates,missing_candidates:report.missing_candidates}));

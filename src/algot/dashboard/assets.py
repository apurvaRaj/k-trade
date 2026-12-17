"""The dashboard's stylesheet and its one small script (ADR-0024: no build, no framework).

CSS is ordered tokens, base, layout, components, sections, responsive, motion. The script is
progressive enhancement only: the page shows every value without it. It never fetches, never
evaluates text, never writes HTML from data, and keeps only one UI preference in localStorage.
"""

from __future__ import annotations

CSS = """
:root{color-scheme:dark;
--ground:#07090e;
--glass:linear-gradient(180deg,rgba(255,255,255,.062),rgba(255,255,255,.032));
--glass-bar:rgba(10,13,20,.72);--glass-hi:rgba(255,255,255,.075);
--well:rgba(3,5,9,.34);--solid:#10141c;--solid-2:#151a24;
--stroke:rgba(255,255,255,.085);--stroke-2:rgba(255,255,255,.15);
--text:#eef1f6;--text-2:#b4bccb;--text-3:#939db0;
--accent:#aab7ff;--accent-bg:rgba(170,183,255,.13);--accent-line:rgba(170,183,255,.5);
--up:#52da9f;--down:#ff8078;--warn:#f4bd52;
--up-bg:rgba(82,218,159,.12);--down-bg:rgba(255,128,120,.13);--warn-bg:rgba(244,189,82,.13);
--up-line:rgba(82,218,159,.38);--down-line:rgba(255,128,120,.4);--warn-line:rgba(244,189,82,.4);
--sans:"Segoe UI Variable Text","Segoe UI",-apple-system,BlinkMacSystemFont,"SF Pro Text",
Inter,system-ui,Roboto,sans-serif;
--display:"Segoe UI Variable Display","Segoe UI",-apple-system,"SF Pro Display","Inter Display",
Inter,system-ui,sans-serif;
--mono:ui-monospace,"Cascadia Mono","SF Mono","JetBrains Mono",Menlo,Consolas,monospace;
--fs-xs:12px;--fs-s:12.5px;--fs-t:13.5px;--fs-b:15px;--fs-h2:16.5px;--fs-h1:21px;
--fs-kpi:30px;
--s1:4px;--s2:8px;--s3:12px;--s4:16px;--s5:24px;--s6:32px;--s7:48px;
--r-s:8px;--r-m:14px;--r-l:20px;--r-pill:999px;
--rail:228px;--ease:cubic-bezier(.23,1,.32,1)}
@supports not ((backdrop-filter:blur(2px)) or (-webkit-backdrop-filter:blur(2px))){
:root{--glass:var(--solid);--glass-bar:#0b0e14}}

/* base */
*{box-sizing:border-box}
html{background:var(--ground);scroll-padding-top:84px;scrollbar-color:#2a3140 var(--ground)}
body{margin:0;color:var(--text);font:var(--fs-b)/1.5 var(--sans);
font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;
text-rendering:optimizeLegibility}
body::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;
background:radial-gradient(70vw 60vh at 4% -12%,rgba(98,108,230,.2),transparent 62%),
radial-gradient(55vw 55vh at 104% 6%,rgba(28,170,160,.11),transparent 60%),
radial-gradient(80vw 60vh at 60% 118%,rgba(98,108,230,.09),transparent 62%)}
::selection{background:rgba(170,183,255,.32);color:#fff}
a{color:var(--accent);text-underline-offset:3px}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:6px}
h1,h2,h3{font-family:var(--display);margin:0}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.skip{position:absolute;left:12px;top:-60px;z-index:20;padding:8px 14px;border-radius:var(--r-s);
background:var(--solid-2);color:var(--text)}
.skip:focus{top:12px}
.i{width:18px;height:18px;flex:none;fill:none;stroke:currentColor;stroke-width:1.6;
stroke-linecap:round;stroke-linejoin:round}
.dim{color:var(--text-3)}.pos{color:var(--up)}.neg{color:var(--down)}
.mono{font-family:var(--mono);font-size:12.5px}

/* layout */
.shell{display:grid;grid-template-columns:var(--rail) minmax(0,1fr);min-height:100vh}
.rail{position:sticky;top:0;height:100vh;display:flex;flex-direction:column;gap:var(--s5);
padding:var(--s5) var(--s3) var(--s4);border-right:1px solid var(--stroke);
background:var(--glass-bar);-webkit-backdrop-filter:blur(24px) saturate(160%);
backdrop-filter:blur(24px) saturate(160%)}
.brand{display:flex;align-items:center;gap:10px;padding:0 var(--s2);font:650 17px/1 var(--display);
letter-spacing:-.01em}
.brand svg{flex:none}
.brand small{display:block;margin-top:3px;font:500 var(--fs-xs)/1 var(--sans);color:var(--text-3);
letter-spacing:0}
.nav{display:flex;flex-direction:column;gap:2px;margin:0;padding:0;list-style:none}
.nav a{position:relative;display:flex;align-items:center;gap:11px;padding:9px 12px;
border-radius:var(--r-m);color:var(--text-2);text-decoration:none;font-size:14px;font-weight:500;
border:1px solid transparent;transition:background-color .18s ease,color .18s ease,
border-color .18s ease}
.nav a .i{color:var(--text-3);transition:color .18s ease}
.nav a[aria-current]{color:var(--text);background:var(--glass-hi);border-color:var(--stroke-2);
box-shadow:inset 0 1px 0 rgba(255,255,255,.08),0 6px 16px -10px rgba(0,0,0,.8)}
.nav a[aria-current] .i{color:var(--accent)}
.nav .flag{margin-left:auto;width:8px;height:8px;border-radius:50%}
.flag.warn{background:var(--warn)}
.flag.bad{background:var(--down);border-radius:2px;transform:rotate(45deg)}
.rail-foot{margin-top:auto;padding:var(--s3);border:1px solid var(--stroke);
border-radius:var(--r-m);
background:var(--well);font-size:var(--fs-s);color:var(--text-2);line-height:1.45}
.rail-foot b{display:flex;align-items:center;gap:7px;color:var(--text);font-weight:600;
margin-bottom:4px}
.rail-foot .i{width:15px;height:15px;color:var(--accent)}
.page{min-width:0}
.topbar{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:var(--s4);
min-height:68px;padding:10px var(--s6);border-bottom:1px solid var(--stroke);
background:var(--glass-bar);
-webkit-backdrop-filter:blur(24px) saturate(160%);backdrop-filter:blur(24px) saturate(160%)}
.topbar h1{font-size:var(--fs-h1);font-weight:650;letter-spacing:-.015em;line-height:1.2;
white-space:nowrap}
.topbar h1 small{display:block;font:500 var(--fs-s)/1.3 var(--sans);color:var(--text-3);
letter-spacing:0}
.daynav{display:flex;gap:6px}
.daynav a{display:grid;place-items:center;width:34px;height:34px;border-radius:var(--r-pill);
color:var(--text-2);border:1px solid var(--stroke-2);background:var(--glass-hi);
transition:color .15s ease,border-color .15s ease,transform .12s var(--ease)}
.daynav a:active{transform:scale(.94)}
.bar-meta{margin-left:auto;display:flex;align-items:center;gap:var(--s3);flex-wrap:wrap;
justify-content:flex-end;font-size:var(--fs-s);color:var(--text-2)}
.gen{white-space:nowrap}
.gen .ago:not(:empty)::before{content:" · "}
.gen.stale .ago{color:var(--warn)}
.chip{display:inline-flex;align-items:center;gap:6px;padding:5px 11px 5px 9px;
border-radius:var(--r-pill);
border:1px solid var(--stroke-2);background:var(--glass-hi);color:var(--text);font-size:var(--fs-s);
font-weight:550;white-space:nowrap}
.chip .i{width:14px;height:14px;color:var(--accent)}
main{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:20px;align-items:start;
max-width:1560px;padding:var(--s5) var(--s6) var(--s4)}
.col{display:grid;gap:20px;min-width:0}
.sub{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:20px;align-items:stretch}
.s3{grid-column:span 3}.s6{grid-column:span 6}.s4{grid-column:span 4}.s5{grid-column:span 5}
.s7{grid-column:span 7}
.s8{grid-column:span 8}.s12{grid-column:span 12}
footer{max-width:1560px;padding:var(--s3) var(--s6) var(--s7);color:var(--text-3);
font-size:var(--fs-s)}

/* components */
.panel{min-width:0;position:relative;padding:20px 22px 22px;border-radius:var(--r-l);
background:var(--glass);border:1px solid var(--stroke);
box-shadow:inset 0 1px 0 rgba(255,255,255,.06),0 24px 48px -30px rgba(0,0,0,.75);
-webkit-backdrop-filter:blur(18px) saturate(150%);backdrop-filter:blur(18px) saturate(150%)}
.panel::before{content:"";position:absolute;inset:0;padding:1px;border-radius:inherit;
pointer-events:none;
background:linear-gradient(165deg,rgba(255,255,255,.2),rgba(255,255,255,.05) 30%,rgba(255,255,255,
0) 55%,
rgba(170,183,255,.1));-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);
-webkit-mask-composite:xor;mask:linear-gradient(#000 0 0) content-box exclude,
linear-gradient(#000 0 0)}
.ph{display:flex;align-items:center;gap:10px;margin-bottom:var(--s4)}
.ph h2{font-size:var(--fs-h2);font-weight:620;letter-spacing:-.005em}
.ph .i{color:var(--accent)}
.ph{flex-wrap:wrap}
.ph .meta{margin-left:auto;color:var(--text-3);font-size:var(--fs-s);text-align:right}
h3{display:flex;align-items:baseline;gap:8px;margin:var(--s5) 0 var(--s2);
font:600 var(--fs-t)/1.3 var(--sans);
color:var(--text-2)}
.ph+h3,.panel>h3:first-child{margin-top:0}
h3 .count{font-weight:500;color:var(--text-3);font-size:var(--fs-s)}
.b{display:inline-flex;align-items:center;gap:6px;padding:2px 9px 2px 7px;
border-radius:var(--r-pill);
font:600 var(--fs-xs)/1.5 var(--sans);letter-spacing:.02em;white-space:nowrap;color:var(--text-2);
background:rgba(255,255,255,.06);border:1px solid var(--stroke-2)}
.b::before{content:"";width:6px;height:6px;border-radius:2px;background:currentColor;opacity:.75}
.b.good{color:var(--up);background:var(--up-bg);border-color:var(--up-line)}
.b.good::before{border-radius:50%}
.b.warn{color:var(--warn);background:var(--warn-bg);border-color:var(--warn-line)}
.b.warn::before{border-radius:0;clip-path:polygon(50% 0,100% 100%,0 100%);width:8px;height:7px}
.b.bad{color:var(--down);background:var(--down-bg);border-color:var(--down-line)}
.b.bad::before{transform:rotate(45deg);border-radius:1px}
.tw{overflow:auto;border-radius:var(--r-m);border:1px solid var(--stroke);
background:linear-gradient(90deg,var(--solid) 45%,rgba(16,20,28,0)) left/32px 100% no-repeat local,
linear-gradient(270deg,var(--solid) 45%,rgba(16,20,28,0)) right/32px 100% no-repeat local,
linear-gradient(90deg,rgba(170,183,255,.24),rgba(170,183,255,0)) left/16px 100% no-repeat scroll,
linear-gradient(270deg,rgba(170,183,255,.24),rgba(170,183,255,0)) right/16px 100% no-repeat scroll,
var(--solid);scrollbar-width:thin;scrollbar-color:#3a4356 transparent}
.tw::-webkit-scrollbar{height:8px;width:8px}
.tw::-webkit-scrollbar-thumb{background:#3a4356;border-radius:8px}
.tw.scroll{max-height:440px}
table{border-collapse:separate;border-spacing:0;width:100%;font-size:var(--fs-t);line-height:1.35}
th{position:sticky;top:0;z-index:1;padding:9px 12px;text-align:left;white-space:nowrap;
font-size:var(--fs-s);font-weight:550;color:var(--text-3);background:var(--solid);
border-bottom:1px solid var(--stroke-2)}
td{padding:9px 12px;white-space:nowrap;border-top:1px solid var(--stroke);vertical-align:middle}
tbody tr:first-child td{border-top:0}
th.n,td.n{text-align:right}
td.txt{white-space:normal;overflow-wrap:anywhere;min-width:30ch;max-width:80ch;color:var(--text-2)}
td:first-child{font-weight:550}
@media (hover:hover) and (pointer:fine){tbody tr:hover td{background:rgba(255,255,255,.035)}}
.sort{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:5px;border-radius:4px}
.sort::after{content:"";width:0;height:0;border:4px solid transparent;border-top-color:currentColor;
margin-top:4px;opacity:.35}
th[aria-sort] .sort{color:var(--text)}
th[aria-sort] .sort::after{opacity:1}
th[aria-sort=ascending] .sort::after{border-top-color:transparent;border-bottom-color:currentColor;
margin:0 0 4px}
.sort:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
dl.kv{display:grid;margin:0;border:1px solid var(--stroke);border-radius:var(--r-m);overflow:hidden;
background:var(--well)}
dl.kv>div{display:grid;grid-template-columns:minmax(96px,38%) minmax(0,1fr);gap:var(--s3);
padding:9px 14px;border-top:1px solid var(--stroke)}
dl.kv>div:first-child{border-top:0}
dl.kv dt{color:var(--text-3);font-size:var(--fs-t)}
dl.kv dd{margin:0;font-size:var(--fs-t);overflow-wrap:anywhere}
.empty{margin:0;padding:12px 14px;border-radius:var(--r-m);border:1px dashed var(--stroke-2);
color:var(--text-3);font-size:var(--fs-t)}
.err{display:flex;align-items:center;gap:8px;margin:0;padding:12px 14px;border-radius:var(--r-m);
color:var(--down);background:var(--down-bg);border:1px solid var(--down-line);font-size:var(--fs-t);
font-weight:550}
.bar{height:8px;border-radius:var(--r-pill);background:rgba(255,255,255,.07);overflow:hidden}
.bar i{display:block;height:100%;border-radius:inherit;background:var(--text-2)}
.bar.good i{background:var(--up)}.bar.warn i{background:var(--warn)}
.bar.bad i{background:var(--down)}
details{margin-top:var(--s4);border:1px solid var(--stroke);border-radius:var(--r-m);
background:var(--well)}
summary{display:flex;align-items:center;gap:8px;padding:11px 14px;cursor:pointer;
color:var(--text-2);
font-size:var(--fs-t);font-weight:550;list-style:none}
summary::-webkit-details-marker{display:none}
summary::before{content:"";width:7px;height:7px;border:solid currentColor;
border-width:0 1.6px 1.6px 0;
transform:rotate(-45deg);transition:transform .2s var(--ease);margin-right:4px}
details[open]>summary::before{transform:rotate(45deg)}
details[open]>summary{border-bottom:1px solid var(--stroke)}
details .tw{border:0;border-radius:0 0 var(--r-m) var(--r-m);background:none;max-height:460px}
.tools{display:flex;align-items:center;gap:var(--s3);padding:10px 14px 0}
.tools:empty{display:none}
.filter{width:min(280px,100%);padding:7px 12px;border-radius:var(--r-pill);
border:1px solid var(--stroke-2);
background:rgba(0,0,0,.25);color:var(--text);font:inherit;font-size:var(--fs-t)}
.filter::placeholder{color:var(--text-3)}
.filter:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.filter-n{color:var(--text-3);font-size:var(--fs-s)}
.switch{display:inline-flex;align-items:center;gap:8px;cursor:pointer;color:var(--text-2);
white-space:nowrap}
.switch input{appearance:none;margin:0;width:30px;height:18px;border-radius:var(--r-pill);
position:relative;
background:rgba(255,255,255,.12);border:1px solid var(--stroke-2);cursor:pointer;
transition:background-color .2s ease}
.switch input::after{content:"";position:absolute;top:2px;left:2px;width:12px;height:12px;
border-radius:50%;
background:var(--text-2);transition:transform .2s var(--ease),background-color .2s ease}
.switch input:checked{background:var(--accent-bg);border-color:var(--accent-line)}
.switch input:checked::after{transform:translateX(12px);background:var(--accent)}
.lg{display:inline-block;width:10px;height:10px;border-radius:3px;flex:none}
.tip{display:none}

/* overview */
.verdict-p{display:grid;grid-template-columns:minmax(220px,1fr) minmax(0,3.2fr);
column-gap:var(--s6);
align-items:start}
.verdict-p>.ph{grid-column:1/-1}
.verdict{display:flex;align-items:center;gap:14px}
.orb{display:grid;place-items:center;width:48px;height:48px;flex:none;border-radius:50%;
border:1px solid var(--stroke-2);background:var(--glass-hi)}
.orb .i{width:24px;height:24px;stroke-width:1.8}
.orb.good{color:var(--up);background:var(--up-bg);border-color:var(--up-line)}
.orb.warn{color:var(--warn);background:var(--warn-bg);border-color:var(--warn-line)}
.orb.bad{color:var(--down);background:var(--down-bg);border-color:var(--down-line)}
.verdict p{margin:0;font:650 24px/1.2 var(--display);letter-spacing:-.015em}
.verdict small{display:block;font:400 var(--fs-t)/1.4 var(--sans);color:var(--text-2);
letter-spacing:0}
.checks{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(3,minmax(0,
1fr));
column-gap:var(--s5)}
.checks a{display:grid;grid-template-columns:20px minmax(0,1fr);grid-template-rows:auto auto;
column-gap:10px;
align-items:center;
row-gap:1px;padding:9px 6px;border-bottom:1px solid var(--stroke);color:var(--text-2);
text-decoration:none;
font-size:var(--fs-t);border-radius:6px;transition:background-color .15s ease}
@media (hover:hover) and (pointer:fine){.checks a:hover{background:rgba(255,255,255,.04)}}
.checks .i{grid-row:1/3;width:18px;height:18px;color:var(--text-3)}
.checks .good .i{color:var(--up)}.checks .warn .i{color:var(--warn)}
.checks .bad .i{color:var(--down)}
.checks b{font-weight:550;color:var(--text)}
.checks span{font-size:var(--fs-s);overflow-wrap:anywhere}
.checks .warn span{color:var(--warn)}.checks .bad span{color:var(--down)}
.life{margin:0 0 var(--s4)}
.life .bar{margin-top:6px}
.life p{display:flex;justify-content:space-between;margin:0;font-size:var(--fs-s);
color:var(--text-3)}
.kite-state{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;margin:0 0 var(--s3);
font-size:var(--fs-t);color:var(--text-2)}
.kpi-k{color:var(--text-2);font-size:var(--fs-t)}
.kpi{font:650 var(--fs-kpi)/1.15 var(--display);letter-spacing:-.02em;margin:2px 0 var(--s4)}
.kpi small{font:500 var(--fs-t) var(--sans);color:var(--text-3);margin-left:6px;letter-spacing:0}
.runway{position:relative;height:14px;border-radius:var(--r-pill);background:rgba(255,255,255,.07);
border:1px solid var(--stroke);overflow:hidden}
.runway .fill{position:absolute;inset:0 auto 0 0;border-radius:inherit;background:var(--up)}
.runway .fill.warn{background:var(--warn)}.runway .fill.bad{background:var(--down)}
.runway .th{position:absolute;top:0;bottom:0;width:1px;background:rgba(255,255,255,.35)}
.runway-axis{position:relative;display:flex;justify-content:space-between;margin-top:6px;
color:var(--text-3);font-size:var(--fs-xs)}
.runway-axis span:nth-child(2){position:absolute;left:50%;transform:translateX(-50%)}
.runway-axis span:nth-child(3){position:absolute;left:80%;transform:translateX(-50%)}
.eq{margin:var(--s4) 0 0;color:var(--text-2);font-size:var(--fs-t)}
.eq b{color:var(--text);font-weight:600}
.runway-p{display:flex;flex-direction:column}
.mini-stats{display:grid;grid-template-columns:1fr 1fr;gap:var(--s3);margin:auto 0 0;
padding-top:var(--s4)}
.mini-stats>div{padding:10px 12px;border-radius:var(--r-m);background:var(--well);
border:1px solid var(--stroke)}
.mini-stats dt{color:var(--text-3);font-size:var(--fs-s)}
.mini-stats dd{margin:2px 0 0;font-weight:600;font-size:16px}
.today-p{display:flex;flex-direction:column}
.today{flex:1;display:grid;grid-template-columns:1fr 1fr;grid-auto-rows:1fr;gap:var(--s3);margin:0}
.today>div{display:flex;flex-direction:column;justify-content:space-between;gap:var(--s2);
padding:12px 14px;min-width:0;
border-radius:var(--r-m);background:var(--well);border:1px solid var(--stroke)}
.today dt{color:var(--text-2);font-size:var(--fs-t)}
.today dd{margin:0;font:650 24px/1.2 var(--display);letter-spacing:-.015em}
.today dd small{display:block;font:400 var(--fs-s)/1.3 var(--sans);color:var(--text-3);
letter-spacing:0}

/* timeline */
.tl{overflow-x:auto;padding-bottom:2px}
.tl-in{position:relative;min-width:760px}
.lane{display:grid;grid-template-columns:92px minmax(0,1fr);align-items:center;
border-top:1px solid var(--stroke)}
.lane.axis{border-top:0;height:26px}
.ln{font-size:var(--fs-s);color:var(--text-3);font-weight:550}
.lt{position:relative;height:38px}
.lane.axis .lt{height:26px}
.lane.pos .lt{height:calc(var(--rows) * 28px + 10px)}
.tk{position:absolute;top:4px;transform:translateX(-50%);font-size:var(--fs-xs);color:var(--text-3)}
.mkt{position:absolute;bottom:2px;height:3px;border-radius:2px;background:var(--accent-line)}
.tl-over{position:absolute;top:26px;bottom:0;left:92px;right:0;pointer-events:none}
.tl-hours{position:absolute;top:0;bottom:0;background:rgba(170,183,255,.045);
border-left:1px dashed rgba(170,183,255,.3);border-right:1px dashed rgba(170,183,255,.3)}
.now{position:absolute;top:-22px;bottom:0;width:0;border-left:1.5px solid var(--accent)}
.now span{position:absolute;top:0;left:6px;padding:1px 7px;border-radius:var(--r-pill);
white-space:nowrap;
background:var(--accent);color:#0b1024;font-size:var(--fs-xs);font-weight:650}
.lane-empty{position:absolute;left:8px;top:50%;transform:translateY(-50%);font-size:var(--fs-s);
color:var(--text-3)}
.mk{position:absolute;top:50%;z-index:2;width:12px;height:12px;margin:-6px 0 0 -6px;cursor:default;
border-radius:50%;background:var(--text-2)}
.mk.run{background:var(--accent);border-radius:2px;transform:rotate(45deg);width:10px;height:10px;
margin:-5px 0 0 -5px}
.mk.run.end{background:none;border:2px solid var(--accent)}
.mk.kite{background:none;border:2px solid var(--accent)}
.mk.uni{border-radius:3px;background:var(--text-2)}
.mk.sess{width:3px;height:24px;margin:-12px 0 0 -1.5px;border-radius:2px;background:var(--up)}
.mk.ord{background:none;width:0;height:0;border-radius:0;border:6px solid transparent;
margin:-6px 0 0 -6px}
.mk.ord.buy{border-bottom:10px solid var(--text);border-top-width:0;margin-top:-5px}
.mk.ord.sell{border-top:10px solid var(--text);border-bottom-width:0;margin-top:-5px}
.mk.ev{width:10px;height:10px;margin:-5px 0 0 -5px;background:var(--text-3)}
.mk.ev.good{background:var(--up)}
.mk.ev.warn{background:var(--warn);border-radius:0;clip-path:polygon(50% 0,100% 100%,0 100%);
width:12px;height:11px;margin:-6px 0 0 -6px}
.mk.ev.bad{background:var(--down);border-radius:1px;transform:rotate(45deg)}
.mk.rec{border-radius:3px;background:none;border:2px solid var(--up);width:10px;height:10px;
margin:-5px 0 0 -5px}
.mk.rec.bad{border-color:var(--down)}.mk.rec.warn{border-color:var(--warn)}
.span{position:absolute;top:calc(var(--row) * 28px + 6px);height:22px;min-width:6px;
border-radius:6px;
display:flex;align-items:center;padding:0 7px;font-size:var(--fs-xs);white-space:nowrap;
background:rgba(255,255,255,.08);border:1px solid var(--stroke-2);color:var(--text)}
.span.up{background:var(--up-bg);border-color:var(--up-line)}
.span.down{background:var(--down-bg);border-color:var(--down-line)}
.span b{font-weight:600;overflow:visible}
.mk .tip,.span .tip,.pbars .tip{position:absolute;bottom:calc(100% + 8px);left:50%;z-index:6;
transform:translateX(-50%);padding:6px 10px;border-radius:var(--r-s);white-space:nowrap;
background:#1b2130;border:1px solid var(--stroke-2);color:var(--text);
font:500 var(--fs-s)/1.35 var(--sans);
box-shadow:0 10px 24px -8px rgba(0,0,0,.7);pointer-events:none}
.mk.run .tip,.mk.ev.bad .tip{transform:rotate(-45deg) translate(-50%,0);transform-origin:0 0}
.span .tip{left:0;transform:none}
.mk:hover .tip,.mk:focus .tip,.span:hover .tip,.span:focus .tip,.pbars li:hover .tip,
.pbars li:focus .tip{display:block}
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;list-style:none;margin:var(--s4) 0 0;padding:0;
color:var(--text-3);font-size:var(--fs-s)}
.legend li{display:flex;align-items:center;gap:7px;white-space:nowrap}
.key{display:inline-block;flex:none;width:10px;height:10px;border-radius:50%;
background:var(--text-3)}
.key.k-mkt{width:16px;height:10px;border-radius:3px;background:rgba(170,183,255,.12);
border:1px dashed var(--accent-line)}
.key.k-run{width:8px;height:8px;border-radius:1px;background:var(--accent);transform:rotate(45deg)}
.key.k-login{background:none;border:2px solid var(--accent)}
.key.k-sess{width:3px;height:13px;border-radius:2px;background:var(--up)}
.key.k-uni{border-radius:3px;background:var(--text-2)}
.key.k-up,.key.k-down{width:18px;height:10px;border-radius:3px;background:var(--up-bg);
border:1px solid var(--up-line)}
.key.k-down{background:var(--down-bg);border-color:var(--down-line)}
.key.k-buy,.key.k-sell{width:0;height:0;border-radius:0;background:none;
border:5px solid transparent}
.key.k-buy{border-bottom:9px solid var(--text);border-top-width:0}
.key.k-sell{border-top:9px solid var(--text);border-bottom-width:0}
.key.k-warn{width:11px;border-radius:0;background:var(--warn);clip-path:polygon(50% 0,100% 100%,
0 100%)}
.key.k-rec{border-radius:3px;background:none;border:2px solid var(--up)}

/* p&l */
.pstats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--s3);
margin:0 0 var(--s4)}
.pstats>div{padding:10px 14px;border-radius:var(--r-m);background:var(--well);
border:1px solid var(--stroke)}
.pstats dt{color:var(--text-3);font-size:var(--fs-s)}
.pstats dd{margin:2px 0 0;font:650 18px/1.3 var(--display)}
.pstats small{font:400 var(--fs-s) var(--sans);color:var(--text-3)}
.pchart{display:grid;grid-template-columns:auto minmax(0,1fr);gap:12px;height:190px;
margin-bottom:var(--s3)}
.scale{position:relative;width:64px;margin-bottom:22px;color:var(--text-3);font-size:var(--fs-xs)}
.scale span{position:absolute;right:0;transform:translateY(-50%)}
.pbars{position:relative;display:flex;gap:6px;margin:0;padding:0;list-style:none}
.pbars li{position:relative;flex:1;display:grid;grid-template-rows:minmax(0,1fr) 22px;
min-width:10px;
border-radius:6px;outline-offset:1px}
.pbars .pc{position:relative;border-radius:6px;transition:background-color .15s ease}
.pbars .pc::after{content:"";position:absolute;left:0;right:0;top:var(--z);
border-top:1px solid var(--stroke-2)}
.pbars .pc i{position:absolute;left:18%;right:18%;border-radius:4px;background:var(--text-3)}
.pbars .up i{background:var(--up)}.pbars .down i{background:var(--down)}
.pbars .flat i{background:var(--text-3)}
.pbars .d{align-self:end;text-align:center;font-size:var(--fs-xs);color:var(--text-3)}
.pbars .cur .d{color:var(--text);font-weight:650}
.pbars .cur .pc{background:rgba(255,255,255,.04)}
@media (hover:hover) and (pointer:fine){.pbars li:hover .pc{background:rgba(255,255,255,.06)}}
.pbars .tip{bottom:auto;top:-6px;transform:translate(-50%,-100%)}

/* universe */
.split{height:12px;border-radius:var(--r-pill);background:repeating-linear-gradient(-45deg,
rgba(255,255,255,.1) 0 4px,rgba(255,255,255,.04) 4px 8px);overflow:hidden;
border:1px solid var(--stroke)}
.split i{display:block;height:100%;background:var(--accent);border-radius:inherit}
.split-k{display:flex;justify-content:space-between;margin-top:7px;font-size:var(--fs-s);
color:var(--text-2)}
.split-k span{display:flex;align-items:center;gap:7px}
.lg.in{background:var(--accent)}
.lg.out{background:repeating-linear-gradient(-45deg,rgba(255,255,255,.3) 0 2px,rgba(255,255,255,
.08) 2px 4px)}
.reasons{list-style:none;margin:0;padding:0;display:grid;gap:10px}
.reasons li{display:grid;grid-template-columns:minmax(0,1fr) 5ch;grid-template-areas:"k v" "b b";
gap:5px 12px;font-size:var(--fs-t)}
.rk{grid-area:k;color:var(--text-2)}.rv{grid-area:v;text-align:right;font-weight:600}
.rb{grid-area:b;height:6px;border-radius:var(--r-pill);background:rgba(255,255,255,.06);
overflow:hidden}
.rb i{display:block;height:100%;border-radius:inherit;background:var(--accent)}
.facts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--s3);
margin:0 0 var(--s4)}
.facts>div{padding:10px 12px;border-radius:var(--r-m);background:var(--well);
border:1px solid var(--stroke);
min-width:0}
.facts dt{color:var(--text-3);font-size:var(--fs-s)}
.facts dd{margin:2px 0 0;font-weight:600;font-size:16px;overflow-wrap:anywhere}

/* orders and data */
.fillq{display:inline-flex;align-items:center;gap:8px}
.mini{display:inline-block;width:42px;height:5px;border-radius:var(--r-pill);background:rgba(255,
255,255,.1);
overflow:hidden}
.mini i{display:block;height:100%;background:var(--warn);border-radius:inherit}
.mini.done i{background:var(--up)}
.vol{display:flex;align-items:baseline;justify-content:space-between;gap:var(--s3);
margin-bottom:var(--s2)}
.vol .kpi{margin:0;font-size:24px}
.vol+.bar{margin-bottom:var(--s4)}
.pair{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:0 var(--s5)}
.pair>div>h3:first-child{margin-top:0}
.panel{container-type:inline-size}
@container (max-width:780px){.pair{grid-template-columns:minmax(0,1fr)}
.pair>div+div>h3:first-child{margin-top:var(--s5)}}

/* static index */
ul.days{list-style:none;padding:0;margin:0;display:grid;gap:var(--s2);
grid-template-columns:repeat(auto-fill,minmax(220px,1fr))}
ul.days a{display:flex;flex-direction:column;gap:2px;padding:14px 16px;border-radius:var(--r-m);
background:var(--well);border:1px solid var(--stroke);color:var(--text);text-decoration:none;
transition:border-color .15s ease,background-color .15s ease}
ul.days b{font-weight:600}
ul.days span{color:var(--text-3);font-size:var(--fs-s)}
.index-main{display:block;max-width:980px}
.index footer{padding:var(--s4) 0}

/* responsive */
@media (hover:hover) and (pointer:fine){
.nav a:hover{color:var(--text);background:rgba(255,255,255,.04)}
.daynav a:hover{color:var(--text);border-color:var(--accent-line)}
summary:hover{color:var(--text)}
ul.days a:hover{border-color:var(--accent-line);background:var(--glass-hi)}}
@media (max-width:1360px){.checks{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:1100px){.verdict-p{grid-template-columns:minmax(0,1fr)}
.verdict{margin-bottom:var(--s3)}}
@media (max-width:1100px){
.shell{display:block}
.rail{position:sticky;top:0;z-index:6;height:auto;flex-direction:row;align-items:center;
gap:var(--s3);
padding:8px var(--s4);border-right:0;border-bottom:1px solid var(--stroke)}
.brand small,.rail-foot{display:none}
.rail>nav{flex:1;min-width:0}
.nav{flex-direction:row;overflow-x:auto;scrollbar-width:none;gap:4px;
-webkit-mask:linear-gradient(90deg,#000 calc(100% - 28px),transparent);
mask:linear-gradient(90deg,#000 calc(100% - 28px),transparent);padding-right:24px}
.nav::-webkit-scrollbar{display:none}
.nav a{padding:7px 12px;white-space:nowrap;font-size:var(--fs-t)}
.nav .flag{margin-left:2px}
.topbar{position:static;padding:14px var(--s5)}
main{padding:var(--s4) var(--s5);gap:var(--s4)}
.col{gap:var(--s4)}
html{scroll-padding-top:64px}
.s8,.s7,.s5,.col.s5,.sub>.s4,.sub>.s8{grid-column:span 12}
footer{padding:var(--s3) var(--s5) var(--s6)}}
@media (max-width:760px){.sub>.panel{grid-column:span 12}}
@media (max-width:640px){
.brand span.word{display:none}
.topbar{flex-wrap:wrap;gap:var(--s3);padding:12px var(--s4)}
.bar-meta{margin-left:0;width:100%;justify-content:flex-start}
main{padding:var(--s3);gap:var(--s3)}
.panel{padding:16px 14px 16px;border-radius:var(--r-m)}
.today{grid-template-columns:1fr 1fr}
.facts{grid-template-columns:1fr 1fr}
.pstats{grid-template-columns:1fr}
.pstats>div{display:flex;justify-content:space-between;align-items:baseline}
.verdict p{font-size:20px}
#timeline .meta{flex-basis:100%;margin-left:28px;text-align:left}
.kpi{font-size:26px}
.checks{grid-template-columns:minmax(0,1fr)}
td,th{padding:8px 11px}
.tw td:first-child,.tw th:first-child{position:sticky;left:0;z-index:1;background:var(--solid)}
.tw th:first-child{z-index:2}
table.stack thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
table.stack,table.stack tbody{display:block}
table.stack tr{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr) minmax(0,1fr);
gap:10px 14px;padding:12px 14px;
border-top:1px solid var(--stroke)}
table.stack tbody tr:first-child{border-top:0}
.tw table.stack td{position:static;display:block;min-width:0;max-width:none;padding:0;border:0;
background:none;text-align:left;white-space:normal;overflow-wrap:anywhere}
table.stack td::before{content:attr(data-label);display:block;margin-bottom:2px;
font:500 var(--fs-xs)/1.3 var(--sans);
color:var(--text-3)}
table.stack td.txt{grid-column:1/-1}
.tw table.stack .b{white-space:normal}
table.stack td:first-child{font-size:var(--fs-b)}
#t-events td:nth-child(2){grid-column:span 2}
.tw.scroll:has(table.stack){max-height:none}
.pchart{height:160px}
footer{padding:var(--s2) var(--s4) var(--s6)}}

/* stock charts */
.sc-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,420px),1fr));gap:var(--s4)}
.sc-card{min-width:0;padding:12px 14px;border-radius:12px;background:rgba(255,255,255,.03);
border:1px solid rgba(255,255,255,.08)}
.sc-card h3{margin:0 0 6px}
.sc{display:block;width:100%;height:auto}
.sc .grid{stroke:rgba(255,255,255,.07);stroke-width:1}
.sc .ax{fill:var(--text-3);font:10px var(--sans)}
.sc .cu line,.sc .cu rect{stroke:var(--up);fill:var(--up)}
.sc .cd line,.sc .cd rect{stroke:var(--down);fill:var(--down)}
.sc .cu line,.sc .cd line{stroke-width:1}
.sc .vwap{fill:none;stroke:var(--warn);stroke-width:1.2;opacity:.85}
.sc line.ln-entry{stroke:var(--accent);stroke-width:1;stroke-dasharray:2 3}
.sc line.ln-stop{stroke:var(--warn);stroke-width:1;stroke-dasharray:6 4}
.sc .fill{stroke:#000;stroke-width:.6}.sc .fb{fill:var(--accent)}.sc .fs{fill:var(--text)}
.note{color:var(--text-3);font-size:var(--fs-s);margin:0 0 var(--s3)}

/* motion */
@media (prefers-reduced-motion:no-preference){
.live .orb.good{animation:breathe 2.8s ease-in-out infinite}
@keyframes breathe{50%{box-shadow:0 0 0 6px rgba(82,218,159,.08)}}}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
"""

# Progressive enhancement only. Adds: relative "updated" time, table sort, quick filter,
# section highlight in the navigation, an opt-in auto-refresh of the same URL, and keys
# ([ and ] for the previous and next day, / for the filter). No fetch, no eval, no innerHTML.
JS = """
(function () {
  "use strict";
  var d = document, body = d.body, each = Array.prototype.forEach;
  var isStatic = body.getAttribute("data-static") === "1";
  body.classList.add("js");

  function ago(sec) {
    if (sec < 45) return "just now";
    var m = Math.round(sec / 60);
    if (m < 60) return m + " min ago";
    var h = Math.floor(m / 60);
    if (h < 48) return h + " h " + (m % 60) + " min ago";
    return Math.round(h / 24) + " days ago";
  }
  function tick() {
    each.call(d.querySelectorAll("[data-epoch]"), function (el) {
      var out = el.querySelector(".ago");
      var sec = Date.now() / 1000 - Number(el.getAttribute("data-epoch"));
      if (!out || !isFinite(sec)) return;
      out.textContent = ago(Math.max(0, sec));
      el.classList.toggle("stale", !isStatic && sec > 300);
    });
  }
  tick();
  setInterval(tick, 30000);

  function key(td) {
    var v = td.getAttribute("data-v");
    return v === null ? td.textContent.trim().toLowerCase() : Number(v);
  }
  function sortBy(table, th, i) {
    var asc = th.getAttribute("aria-sort") !== "ascending";
    each.call(th.parentNode.cells, function (c) { c.removeAttribute("aria-sort"); });
    th.setAttribute("aria-sort", asc ? "ascending" : "descending");
    var tb = table.tBodies[0], rows = Array.prototype.slice.call(tb.rows);
    rows.sort(function (a, b) {
      var x = key(a.cells[i]), y = key(b.cells[i]);
      var r = typeof x === "number" && typeof y === "number" ? x - y
        : String(x).localeCompare(String(y), undefined, { numeric: true });
      return asc ? r : -r;
    });
    rows.forEach(function (r) { tb.appendChild(r); });
  }
  each.call(d.querySelectorAll("table.sortable"), function (table) {
    if (!table.tHead || table.tBodies[0].rows.length < 2) return;
    each.call(table.tHead.rows[0].cells, function (th, i) {
      var btn = d.createElement("button");
      btn.type = "button";
      btn.className = "sort";
      btn.title = "Sort by this column";
      while (th.firstChild) btn.appendChild(th.firstChild);
      th.appendChild(btn);
      btn.addEventListener("click", function () { sortBy(table, th, i); });
    });
  });

  each.call(d.querySelectorAll("[data-filter]"), function (host) {
    var table = d.getElementById(host.getAttribute("data-filter"));
    if (!table) return;
    var input = d.createElement("input"), note = d.createElement("span");
    input.type = "search";
    input.className = "filter";
    input.placeholder = host.getAttribute("data-label") || "Filter rows";
    input.setAttribute("aria-label", input.placeholder);
    note.className = "filter-n";
    note.setAttribute("aria-live", "polite");
    host.appendChild(input);
    host.appendChild(note);
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase(), rows = table.tBodies[0].rows, shown = 0;
      each.call(rows, function (r) {
        var hit = !q || r.textContent.toLowerCase().indexOf(q) !== -1;
        r.hidden = !hit;
        if (hit) shown++;
      });
      note.textContent = q ? shown + " of " + rows.length + " rows" : "";
    });
  });

  var links = d.querySelectorAll(".nav a[href^='#']"), nav = d.querySelector(".nav");
  if ("IntersectionObserver" in window && links.length) {
    var byId = {};
    each.call(links, function (a) { byId[a.getAttribute("href").slice(1)] = a; });
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        var a = byId[e.target.id];
        each.call(links, function (l) { l.removeAttribute("aria-current"); });
        a.setAttribute("aria-current", "location");
        if (nav.scrollWidth > nav.clientWidth) {
          nav.scrollLeft += a.getBoundingClientRect().left - nav.getBoundingClientRect().left - 16;
        }
      });
    }, { rootMargin: "-25% 0px -65% 0px" });
    Object.keys(byId).forEach(function (id) {
      var t = d.getElementById(id);
      if (t) io.observe(t);
    });
  }

  var slot = d.getElementById("refresh");
  if (slot && !isStatic) {
    var KEY = "algot.dashboard.autorefresh", timer = null;
    var lab = d.createElement("label"), cb = d.createElement("input");
    var txt = d.createElement("span");
    lab.className = "switch";
    cb.type = "checkbox";
    cb.setAttribute("role", "switch");
    txt.textContent = "Auto-refresh 60 s";
    lab.appendChild(cb);
    lab.appendChild(txt);
    slot.appendChild(lab);
    var arm = function () {
      clearTimeout(timer);
      if (cb.checked) timer = setTimeout(function () { location.reload(); }, 60000);
    };
    try { cb.checked = localStorage.getItem(KEY) === "1"; } catch (e) { cb.checked = false; }
    cb.addEventListener("change", function () {
      try { localStorage.setItem(KEY, cb.checked ? "1" : "0"); } catch (e) { /* private mode */ }
      arm();
    });
    arm();
  }

  d.addEventListener("keydown", function (e) {
    var t = e.target;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (t && /INPUT|TEXTAREA|SELECT/.test(t.tagName)) return;
    var sel = e.key === "[" ? "a[rel=prev]" : e.key === "]" ? "a[rel=next]" : null;
    if (sel) {
      var a = d.querySelector(sel);
      if (a) location.href = a.href;
    } else if (e.key === "/") {
      var f = d.querySelector("input.filter");
      if (!f) return;
      var det = f.closest("details");
      if (det) det.open = true;
      e.preventDefault();
      f.focus();
    }
  });
})();
"""

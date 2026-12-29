/* PtSubscriber 插件页面：原生 DOM，无构建工具，宿主注入的 api 负责鉴权。 */
const UI_VERSION = '1.5.72';
const CSS = `
.pts-root,.pts-ov,.pts-libpop{--acc:#8b5cf6;--acc2:#a78bfa;--sur:#ffffff;--sur2:#f7f7fb;--sur3:#eeeef6;--on:#1f2230;--muted:rgba(31,34,48,.58);--line:rgba(17,24,39,.1);--soft:rgba(139,92,246,.12);--danger:#dc2626;--ok:#16a34a;--warn:#b45309}
.pts-dark{--sur:#1b1e26;--sur2:#232733;--sur3:#2b3040;--on:#e9ebf2;--muted:rgba(233,235,242,.6);--line:rgba(255,255,255,.12);--soft:rgba(139,92,246,.22);--danger:#f87171;--ok:#4ade80;--warn:#fbbf24}
.pts-root{font-size:14px;line-height:1.55;color:var(--on);padding:2px 2px 28px;color-scheme:light}
.pts-root.pts-dark{color-scheme:dark}
.pts-ov{color-scheme:light}
.pts-ov.pts-dark{color-scheme:dark}
.pts-root *,.pts-ov *{box-sizing:border-box}
.pts-head{display:flex;align-items:flex-start;gap:12px;padding:2px 2px 16px}
.pts-ver{display:inline-block;margin-top:5px;font-size:10.6px;font-weight:700;letter-spacing:.4px;color:var(--muted);background:var(--sur2);border:1px solid var(--line);border-radius:6px;padding:0 5px}
.pts-logo{width:38px;height:38px;border-radius:12px;display:grid;place-items:center;flex:none;color:#fff;background:linear-gradient(135deg,var(--acc),var(--acc2));box-shadow:0 6px 18px rgba(139,92,246,.35)}
.pts-head-mid{flex:1;min-width:0}
.pts-head-mid h2{margin:0;font-size:17px;font-weight:750;letter-spacing:.2px}
.pts-head-mid p{margin:2px 0 0;font-size:12.5px;color:var(--muted)}
.pts-icon-btn{width:32px;height:32px;border-radius:9px;border:1px solid var(--line);background:var(--sur);color:var(--muted);display:grid;place-items:center;cursor:pointer;flex:none;transition:.15s}
.pts-icon-btn:hover{color:var(--acc);border-color:rgba(139,92,246,.5);background:var(--soft)}
.pts-tabs{display:inline-flex;gap:4px;padding:4px;border-radius:12px;background:var(--sur2);border:1px solid var(--line);margin-bottom:16px}
.pts-tab{border:0;background:transparent;color:var(--muted);padding:7px 16px;border-radius:9px;cursor:pointer;font-size:13.5px;font-weight:500;font-family:inherit}
.pts-tab.active{background:var(--sur);color:var(--acc);font-weight:650;box-shadow:0 1px 6px rgba(17,24,39,.1)}
.pts-panel{display:none}.pts-panel.active{display:block}
.pts-banner{display:flex;gap:9px;align-items:flex-start;border-radius:12px;padding:11px 14px;font-size:12.8px;margin-bottom:14px;border:1px solid rgba(245,158,11,.4);background:rgba(245,158,11,.1);color:var(--warn);line-height:1.6}
.pts-banner .pts-ico{flex:none;margin-top:2px}
.pts-banner.bad{border-color:rgba(220,38,38,.35);background:rgba(220,38,38,.09);color:var(--danger)}
.pts-banner.info{border-color:rgba(139,92,246,.35);background:var(--soft);color:var(--acc)}
.pts-bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
/* 「订阅中 / 已完结」分区切换：贴在工具条里，和「新建任务」并排 */
.pts-seg{display:inline-flex;gap:3px;padding:3px;border-radius:10px;background:var(--sur2);border:1px solid var(--line);margin-right:2px}
.pts-seg button{border:0;background:transparent;color:var(--muted);padding:5px 12px;border-radius:8px;cursor:pointer;font-size:12.8px;font-weight:600;font-family:inherit;display:inline-flex;align-items:center;gap:5px;transition:.15s}
.pts-seg button:hover{color:var(--acc)}
.pts-seg button.active{background:var(--sur);color:var(--acc);box-shadow:0 1px 5px rgba(17,24,39,.12)}
.pts-seg .n{font-size:11px;padding:0 5px;border-radius:999px;background:var(--soft);color:var(--acc);font-weight:700;min-width:16px;text-align:center}
.pts-seg button.active .n{background:var(--acc);color:#fff}
.pts-btn{border:1px solid var(--line);background:var(--sur);color:var(--on);border-radius:10px;padding:7px 14px;cursor:pointer;font-size:13px;font-family:inherit;font-weight:500;transition:.15s;display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.pts-btn:hover{border-color:rgba(139,92,246,.5);color:var(--acc);background:var(--soft)}
.pts-btn.primary{background:linear-gradient(135deg,var(--acc),var(--acc2));color:#fff;border-color:transparent;box-shadow:0 6px 16px rgba(139,92,246,.3)}
.pts-btn.primary:hover{color:#fff;filter:brightness(1.06)}
.pts-btn.danger{color:var(--danger)}
.pts-btn.danger:hover{border-color:rgba(220,38,38,.5);background:rgba(220,38,38,.1);color:var(--danger)}
.pts-btn:disabled{opacity:.5;cursor:not-allowed;filter:none}
.pts-btn.ghost{border-color:transparent;background:transparent;padding:6px 8px;color:var(--muted)}
.pts-btn.ghost:hover{background:var(--soft)}
.pts-pill{font-size:11.5px;padding:2px 9px;border-radius:999px;background:var(--soft);color:var(--acc);font-weight:650;white-space:nowrap}
.pts-pill.ok{background:rgba(34,197,94,.15);color:var(--ok)}
.pts-pill.anim{background:rgba(14,165,233,.16);color:#0284c7}
.pts-dark .pts-pill.anim{background:rgba(56,189,248,.24);color:#7dd3fc}
.pts-pill.real{background:rgba(139,92,246,.14);color:var(--acc)}
.pts-pill.off{background:rgba(148,163,184,.22);color:var(--muted);font-weight:500}
.pts-pill.tiny{font-size:10.5px;padding:1px 7px}
.pts-muted{color:var(--muted);font-size:12.5px}
.pts-status{display:flex;gap:8px;align-items:center;justify-content:flex-end;flex-wrap:wrap;margin-bottom:8px}
.pts-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;gap:9px;padding:56px 24px;border:1px dashed var(--line);border-radius:18px;background:var(--sur)}
.pts-empty-ico{width:66px;height:66px;border-radius:50%;display:grid;place-items:center;background:var(--sur2);color:var(--acc);margin-bottom:6px}
.pts-empty h3{margin:0;font-size:16.5px;font-weight:700}
.pts-empty p{margin:0;font-size:12.8px;color:var(--muted);max-width:430px;line-height:1.65}
.pts-empty .pts-btn{margin-top:10px}
/* 任务墙固定一行 5 张：一行摆满、海报和数字都完整，不会把第 5 张挤到框外 */
.pts-tasks{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:14px}
.pts-pcard{position:relative;border:1px solid var(--line);border-radius:14px;overflow:hidden;background:var(--sur);cursor:pointer;transition:.18s;display:flex;flex-direction:column}
.pts-pcard:hover{border-color:rgba(139,92,246,.5);box-shadow:0 14px 34px rgba(17,24,39,.2);transform:translateY(-2px)}
.pts-pcard.off{opacity:.58}
.pts-pwrap{position:relative;display:block;line-height:0;background:var(--sur2)}
.pts-poster{width:100%;aspect-ratio:2/3;object-fit:cover;display:block;background:var(--sur2)}
.pts-poster.ph{display:grid;place-items:center;line-height:1;color:rgba(255,255,255,.24);font-weight:800;font-size:58px;background:linear-gradient(165deg,#4b5063,#23262f)}
.pts-pcard.noposter .pts-veil{height:46%}
.pts-veil{position:absolute;left:0;right:0;bottom:0;height:64%;background:linear-gradient(to top,rgba(8,10,16,.93),rgba(8,10,16,.55) 48%,rgba(8,10,16,0));pointer-events:none}
.pts-ptop{position:absolute;left:0;right:0;bottom:0;padding:0 10px 9px;display:flex;flex-direction:column;gap:4px;line-height:1.3}
.pts-pname{min-width:0;font-size:14.2px;font-weight:720;color:#fff;text-shadow:0 1px 8px rgba(0,0,0,.75);word-break:break-word;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.pts-pmeta{display:flex;align-items:center;flex-wrap:wrap;gap:4px 6px;font-size:11px;max-width:100%}
.pts-year{font-weight:700;color:rgba(255,255,255,.84);font-variant-numeric:tabular-nums;flex:none}
.pts-sbadge{font-size:10.4px;font-weight:750;color:#fff;background:rgba(255,255,255,.2);border-radius:5px;padding:1px 5px;flex:none;letter-spacing:.3px;backdrop-filter:blur(3px)}
.pts-sbadge.off{background:rgba(255,255,255,.14);color:rgba(255,255,255,.78)}
/* 已完结归档：绿底实心，和「TMDB 播完但还在补」的灰底区分开 */
.pts-sbadge.done{background:rgba(34,197,94,.92);color:#fff}
.pts-pbody{display:flex;align-items:center;gap:8px;padding:9px 11px 10px;font-size:12px;color:var(--muted)}
.pts-pbody>span:last-child{white-space:nowrap;flex:none}
.pts-pbody .pts-wdone{color:#2e9d63;font-weight:700}
.pts-pbar{position:absolute;left:0;right:0;bottom:0;height:2.5px;background:rgba(139,92,246,.13)}
.pts-pbar>span{display:block;height:100%;background:linear-gradient(90deg,var(--acc),var(--acc2))}
.pts-prog{display:inline-flex;align-items:center;gap:4px;font-weight:700;color:var(--on);font-variant-numeric:tabular-nums;white-space:nowrap;min-width:0}
.pts-prog .pts-ico{opacity:.7}
.pts-pbody .sp{flex:1}
/* 卡片第二行：订阅区间 + 还差几集（小一号，窄卡可换行，别抢主数字的视线） */
.pts-psub{display:flex;align-items:center;gap:6px;padding:0 11px 9px;font-size:10.8px;color:var(--muted);line-height:1.55;font-variant-numeric:tabular-nums;flex-wrap:wrap}
.pts-psub .sp{flex:1}
.pts-psub>span{min-width:0}
/* 媒体库集数标签：卡上写「已入库 X 集」，只显示数字容易和已下集数看混，悬停/点击弹出具体是哪些集 */
.pts-libtag{position:relative;flex:none;color:var(--acc);cursor:help;font-weight:600;border-bottom:1px dashed rgba(139,92,246,.55);padding-bottom:1px;user-select:none;transition:color .15s}
.pts-libtag:hover{color:var(--acc2)}
.pts-libtag.pin{color:var(--acc2)}
.pts-libpop{position:fixed;left:0;top:0;z-index:2000;min-width:96px;max-width:240px;box-sizing:border-box;background:var(--sur);border:1px solid var(--line);border-radius:9px;box-shadow:0 12px 30px rgba(17,24,39,.25);padding:8px 10px;display:none;text-align:left;font-weight:400;font-size:12px;line-height:1.5;color:var(--on)}
.pts-libpop.show{display:block}
.pts-libpop-head{font-size:10.5px;font-weight:750;color:var(--acc);margin-bottom:3px;letter-spacing:.2px}
.pts-libpop-list{font-size:11px;color:var(--on);line-height:1.7;word-break:normal;overflow-wrap:break-word;max-height:120px;overflow:auto}
.pts-libpop-foot{font-size:10px;color:var(--muted);margin-top:4px}
.pts-kebab{width:25px;height:25px;border-radius:7px;border:0;background:transparent;color:var(--muted);cursor:pointer;display:grid;place-items:center;flex:none;padding:0}
.pts-kebab:hover{background:var(--soft);color:var(--acc)}
.pts-kebab.on-poster{position:absolute;top:7px;right:7px;width:27px;height:27px;background:rgba(10,12,18,.46);color:#fff;backdrop-filter:blur(4px);opacity:.5;transition:.16s}
.pts-pcard:hover .pts-kebab.on-poster,.pts-kebab.on-poster:focus{opacity:1}
.pts-kebab.on-poster:hover{background:rgba(10,12,18,.78);color:#fff}
/* 海报右上角「找资源」快捷钮：在 kebab 左边，一点就直接去站点搜这部，不用等计划、不用进插件找资源页 */
.pts-quick.on-poster{position:absolute;top:7px;right:40px;width:27px;height:27px;border:0;border-radius:7px;background:rgba(10,12,18,.46);color:#fff;backdrop-filter:blur(4px);opacity:.5;transition:.16s;display:grid;place-items:center;cursor:pointer;padding:0}
.pts-pcard:hover .pts-quick.on-poster,.pts-quick.on-poster:focus{opacity:1}
.pts-quick.on-poster:hover{background:rgba(139,92,246,.9);color:#fff}
/* 找资源快捷浮层：复用表单壳，窄一点更适合「搜一搜 → 勾选 → 下」 */
.pts-form.pts-qsearch{width:min(880px,100%)}
.pts-qsearch .pts-form-body{display:block;overflow:auto;flex:1;min-height:0}
.pts-qsearch .pts-qmain{padding:18px 20px}
.pts-qsearch .pts-qresults{margin-top:14px}
.pts-qsearch .pts-qempty{padding:22px;text-align:center;color:var(--muted);font-size:12.5px}
.pts-qsearch .pts-qbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:14px}
.pts-qsearch .pts-qstatus{font-size:12px;color:var(--muted);min-width:0}
.pts-menu{position:absolute;right:8px;top:40px;z-index:30;background:var(--sur);border:1px solid var(--line);border-radius:11px;box-shadow:0 16px 36px rgba(0,0,0,.24);padding:5px;min-width:132px;display:flex;flex-direction:column;gap:1px}
.pts-menu button{border:0;background:transparent;color:var(--on);text-align:left;padding:7px 9px;border-radius:7px;font-size:12.6px;cursor:pointer;font-family:inherit;display:flex;align-items:center;gap:8px;white-space:nowrap}
.pts-menu button:hover{background:var(--soft);color:var(--acc)}
.pts-menu button.danger{color:var(--danger)}
.pts-menu button.danger:hover{background:rgba(220,38,38,.12);color:var(--danger)}
.pts-pick{margin-top:12px;border:1px solid var(--line);border-radius:12px;overflow:hidden;background:var(--sur)}
.pts-pick-h{display:flex;align-items:center;gap:7px;padding:8px 11px;background:var(--sur2);font-size:11.8px;color:var(--muted);border-bottom:1px solid var(--line)}
.pts-pick-row{display:flex;gap:10px;align-items:center;padding:8px 11px;cursor:pointer;border-bottom:1px solid var(--line);transition:.12s}
.pts-pick-row:last-child{border-bottom:0}
.pts-pick-row:hover{background:var(--sur2)}
.pts-pick-row.on{background:var(--soft)}
.pts-pick-img{width:36px;height:52px;border-radius:6px;object-fit:cover;flex:none;background:var(--sur2)}
.pts-pick-t{flex:1;min-width:0}
.pts-pick-t b{font-size:13.2px;font-weight:650;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pts-pick-m{font-size:11.5px;color:var(--muted);margin-top:2px}
.pts-pick-row .pts-pill{flex:none}
/* 选中后收起成一行：点整行或「更换」再展开，不占版面 */
.pts-pick.min{border-color:rgba(139,92,246,.4);background:var(--sur)}
.pts-pick-min{display:flex;align-items:center;gap:10px;padding:7px 9px;cursor:pointer;transition:.12s}
.pts-pick-min:hover{background:var(--sur2)}
.pts-pick-min .pts-pick-t b{font-size:13.4px;font-weight:680}
.pts-pick-min .pts-pill{flex:none}
.pts-pick-swap{margin-left:auto;display:inline-flex;align-items:center;gap:4px;flex:none;font-size:12.2px;font-weight:750;color:var(--acc);padding:4px 9px;border-radius:8px;border:1px solid var(--line);background:var(--sur)}
.pts-pick-min:hover .pts-pick-swap{border-color:rgba(139,92,246,.5);background:var(--soft)}
.pts-pick-collapse{margin-left:auto;display:inline-flex;align-items:center;gap:4px;flex:none;font-size:11.8px;font-weight:680;color:var(--muted);cursor:pointer;border:0;background:transparent;padding:3px 6px;border-radius:6px;font-family:inherit}
.pts-pick-collapse:hover{color:var(--acc);background:var(--soft)}
.pts-chips{display:flex;flex-wrap:wrap;gap:6px;flex:1 1 auto;min-width:0}
.pts-chip{border:1px solid var(--line);background:var(--sur);color:var(--on);border-radius:999px;padding:6px 13px;font-size:12.5px;cursor:pointer;transition:.15s;font-family:inherit;font-weight:500}
.pts-chip:hover{border-color:rgba(139,92,246,.55)}
.pts-chip.on{background:linear-gradient(135deg,var(--acc),var(--acc2));border-color:transparent;color:#fff;font-weight:650;box-shadow:0 4px 12px rgba(139,92,246,.3)}
.pts-task-foot{display:flex;gap:6px;align-items:center;padding-top:9px;border-top:1px dashed var(--line);margin-top:auto}
.pts-task-foot .sp{flex:1}
.pts-switch{position:relative;width:40px;height:22px;border-radius:999px;background:rgba(148,163,184,.5);cursor:pointer;flex:none;transition:.2s;border:0;padding:0}
.pts-switch.on{background:linear-gradient(135deg,var(--acc),var(--acc2))}
.pts-switch span{position:absolute;top:3px;left:3px;width:16px;height:16px;border-radius:50%;background:#fff;transition:.2s;box-shadow:0 1px 3px rgba(0,0,0,.25)}
.pts-switch.on span{left:21px}
.pts-tgl{display:inline-flex;align-items:center;gap:9px;font-size:13px;cursor:pointer;user-select:none}
.pts-ov{position:fixed;inset:0;background:rgba(15,17,23,.55);backdrop-filter:blur(3px);z-index:3000;display:flex;align-items:center;justify-content:center;padding:22px}
.pts-form{background:var(--sur);color:var(--on);border-radius:18px;width:min(1100px,100%);max-height:calc(100vh - 44px);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 26px 70px rgba(0,0,0,.4);border:1px solid var(--line)}
.pts-form-head{display:flex;align-items:center;gap:12px;padding:13px 18px;border-bottom:1px solid var(--line);flex:none}
.pts-form-head .mid{flex:1;min-width:0}
.pts-form-title{font-size:15px;font-weight:750;line-height:1.3;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pts-form-sub{font-size:11.8px;color:var(--muted);margin-top:2px;line-height:1.35;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pts-form-body{display:grid;grid-template-columns:1fr 302px;overflow:hidden;flex:1;min-height:0}
.pts-form-main{padding:20px;overflow:auto}
.pts-summary{border-left:1px solid var(--line);padding:20px;overflow:auto;background:var(--sur2)}
.pts-sec{margin-bottom:24px}
.pts-sec:last-child{margin-bottom:4px}
.pts-fold{border:1px solid var(--line);border-radius:14px;padding:12px 14px;background:var(--sur2)}
.pts-fold>summary{cursor:pointer;list-style:none;user-select:none;display:flex;align-items:center;gap:8px;margin:0}
.pts-fold>summary::-webkit-details-marker{display:none}
.pts-fold>summary::after{content:"展开";font-size:11.5px;color:var(--acc);margin-left:auto;font-weight:600}
.pts-fold[open]>summary::after{content:"收起"}
.pts-fold[open]>summary{margin-bottom:11px}
.pts-fold-body{padding-top:2px}
.pts-sec-h{display:flex;align-items:center;gap:8px;margin-bottom:11px}
.pts-sec-h h4{margin:0;font-size:13.8px;font-weight:750}
.pts-req{font-size:10.5px;padding:1px 8px;border-radius:999px;background:rgba(220,38,38,.13);color:var(--danger);font-weight:650}
.pts-sec-desc{font-size:11.8px;color:var(--muted);margin:-6px 0 10px}
.pts-grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.pts-grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.pts-f{display:flex;flex-direction:column;gap:6px;min-width:0}
.pts-f>span{font-size:12.2px;color:var(--muted);font-weight:550}
.pts-f-val{display:inline-flex;align-items:center;align-self:flex-start;font-size:12.8px;font-weight:650;color:var(--acc);background:var(--sur2);border:1px solid var(--line);border-radius:8px;padding:5px 11px}
.pts-in{width:100%;border:1px solid var(--line);background:var(--sur);color:var(--on);border-radius:10px;padding:9px 12px;font-size:13.4px;outline:none;transition:.15s;font-family:inherit;min-width:0}
.pts-in:hover{border-color:rgba(139,92,246,.35)}
.pts-in:focus{border-color:var(--acc);box-shadow:0 0 0 3px rgba(139,92,246,.16)}
.pts-in::placeholder{color:var(--muted);opacity:.65}
.pts-path{position:relative;display:flex;gap:6px;align-items:center;min-width:0}
.pts-path .pts-in{flex:1}
.pts-path-btn{flex:0 0 auto;width:34px;height:34px;display:inline-flex;align-items:center;justify-content:center;border:1px solid var(--line);background:var(--sur);color:var(--muted);border-radius:10px;cursor:pointer;transition:.15s}
.pts-path-btn:hover{color:var(--on);border-color:rgba(139,92,246,.35)}
.pts-path.open .pts-path-btn{color:var(--acc);border-color:var(--acc)}
.pts-path-menu{display:none;position:absolute;top:calc(100% + 4px);left:0;right:0;z-index:45;background:var(--sur);border:1px solid var(--line);border-radius:10px;box-shadow:0 10px 26px rgba(15,23,42,.16);padding:4px;max-height:210px;overflow:auto}
.pts-path.open .pts-path-menu{display:block}
.pts-path-item{display:block;width:100%;text-align:left;border:0;background:none;color:var(--on);font:inherit;font-size:12.6px;padding:7px 9px;border-radius:7px;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pts-path-item:hover{background:rgba(139,92,246,.1)}
.pts-path-item.on{color:var(--acc);font-weight:650}
.pts-path-note{padding:8px 9px;font-size:11.8px;color:var(--muted);line-height:1.5}
.pts-picker{border:1px solid var(--line);border-radius:12px;overflow:hidden;background:var(--sur)}
.pts-picker-bar{display:flex;gap:8px;align-items:center;padding:8px 9px;border-bottom:1px solid var(--line);background:var(--sur2);flex-wrap:wrap}
.pts-picker-bar .pts-in{padding:6px 10px;font-size:12.5px;flex:1;min-width:120px}
/* v1.10.86 站点分栏：常用站点默认展开、非常用站点收起（固定设置里勾好常用的） */
.pts-picker-body{display:flex;flex-direction:column;gap:6px;padding:8px}
.pts-site-group{display:flex;flex-direction:column;gap:3px}
.pts-site-group-h{font-size:11.5px;color:var(--muted);font-weight:600;padding:1px 4px}
.pts-sites{max-height:190px;overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:2px;padding:0}
.pts-site{display:flex;align-items:center;gap:8px;padding:8px;border-radius:8px;cursor:pointer;font-size:12.6px;min-width:0}
.pts-site:hover{background:var(--sur2)}
.pts-site input{accent-color:var(--acc);margin:0;flex:none}
.pts-site .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:1.35}
.pts-site .dom{color:var(--muted);font-size:10.6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:1.2}
.pts-site .pts-pill{grid-column:1 / -1;justify-self:start;margin-top:2px}
/* v1.10.87 固定设置·常用站点行：站名勾选 + 「默认自带」子勾选并排，互不干扰 */
.pts-site-fix{justify-content:space-between;gap:10px;padding:6px 8px;cursor:default}
.pts-site-fix:hover{background:var(--sur2)}
.pts-site-main{display:flex;align-items:center;gap:8px;min-width:0;cursor:pointer;flex:1}
.pts-site-main .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:1.35}
.pts-site-def{display:inline-flex;align-items:center;gap:5px;cursor:pointer;flex:none;font-size:11px;color:var(--muted);padding:2px 7px;border:1px solid var(--line);border-radius:999px;background:var(--sur);transition:.15s}
.pts-site-def:hover{color:var(--acc);border-color:rgba(139,92,246,.4)}
.pts-site-def input{accent-color:var(--acc);margin:0;flex:none;width:13px;height:13px}
.pts-site-def:has(input:checked){color:var(--acc);border-color:rgba(139,92,246,.5);background:rgba(139,92,246,.08);font-weight:650}
/* 非常用站点折叠块 */
.pts-sites-fold{background:var(--sur2);border:1px dashed var(--line);border-radius:10px;padding:7px 9px}
.pts-sites-fold>summary{list-style:none;user-select:none;cursor:pointer;display:flex;align-items:center;gap:7px;margin:0}
.pts-sites-fold>summary::-webkit-details-marker{display:none}
.pts-sites-fold>summary::after{content:"展开";font-size:11.5px;color:var(--acc);margin-left:auto;font-weight:600}
.pts-sites-fold[open]>summary::after{content:"收起"}
.pts-sites-fold[open]>summary{margin-bottom:7px}
.pts-sites-fold .pts-sites{max-height:150px}
.pts-sites-fold .pts-site-group-h{display:none}
.pts-hint{font-size:11.8px;color:var(--muted);background:var(--sur2);border-radius:9px;padding:9px 11px;line-height:1.6;border:1px solid var(--line)}
.pts-seg{display:inline-flex;gap:3px;padding:3px;border-radius:10px;background:var(--sur2);border:1px solid var(--line);align-self:flex-start}
.pts-seg-btn{border:0;background:transparent;color:var(--muted);padding:6px 13px;border-radius:8px;cursor:pointer;font-size:12.6px;font-family:inherit;font-weight:500}
.pts-seg-btn.on{background:var(--sur);color:var(--acc);font-weight:650;box-shadow:0 1px 5px rgba(17,24,39,.1)}
.pts-sum-title{font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);font-weight:750;margin-bottom:6px}
.pts-sum-row{display:flex;justify-content:space-between;gap:10px;padding:7px 0;font-size:12.4px;border-bottom:1px dashed var(--line);align-items:flex-start}
.pts-sum-row:last-of-type{border-bottom:0}
.pts-sum-row>span{color:var(--muted);flex:none}
.pts-sum-row>b{font-weight:650;text-align:right;word-break:break-word;max-width:172px}
.pts-sum-row>b.warn{color:var(--danger);font-weight:600}
.pts-err{color:var(--danger);font-size:13.2px;font-weight:650;margin:0 0 10px;white-space:pre-wrap;display:none}
.pts-err.on{display:block;animation:ptsShake .4s ease}
.pts-err.on::before{content:'⚠ '}
/* 提示条：日期校验 / 导入说明。默认是橙色警告，.ok 绿色确认，.tip 灰色中性说明 */
.pts-warn{font-size:11.8px;line-height:1.6;border-radius:9px;padding:8px 11px;margin-top:8px;color:var(--warn);background:rgba(180,83,9,.1);border:1px solid rgba(180,83,9,.32)}
.pts-warn::before{content:'⚠ '}
.pts-warn.ok{color:var(--ok);background:rgba(22,163,74,.09);border-color:rgba(22,163,74,.3)}
.pts-warn.ok::before{content:'✓ '}
.pts-warn.tip{color:var(--muted);background:var(--sur2);border-color:var(--line)}
.pts-warn.tip::before{content:'· '}
/* 每集更新时间表：一行 5 个，第几集 ↔ 哪天播，一眼对上，不用自己算 */
.pts-epgrid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:4px 8px;padding:2px 0}
.pts-eprow{display:flex;gap:6px;align-items:baseline;font-size:11.6px;color:var(--muted);padding:3px 7px;border-radius:7px;background:var(--sur2)}
.pts-eprow b{color:var(--on);font-weight:650;flex:none}
.pts-epdate{font-variant-numeric:tabular-nums;flex:none}
.pts-eprow.next{background:var(--soft);color:var(--acc);box-shadow:inset 0 0 0 1px rgba(139,92,246,.35)}
.pts-eprow.next b{color:var(--acc)}
.pts-epname{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.8}
.pts-mp-list{max-height:min(50vh,440px);overflow:auto;border:1px solid var(--line);border-radius:12px;padding:2px 12px;background:var(--sur)}
.pts-mp-row{display:flex;gap:10px;align-items:flex-start;padding:10px 2px;border-bottom:1px solid var(--line);cursor:pointer}
.pts-mp-row:last-child{border-bottom:0}
.pts-mp-row.off{cursor:default;opacity:.62}
.pts-mp-row input{accent-color:var(--acc);margin:3px 0 0;flex:none}
.pts-mp-main{flex:1;min-width:0}
.pts-mp-name{font-size:13px;font-weight:650;line-height:1.4;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pts-mp-meta{font-size:11.6px;color:var(--muted);line-height:1.65;margin-top:2px}
.pts-mp-badge{font-size:10.6px;font-weight:700;padding:1px 7px;border-radius:20px;border:1px solid var(--line);color:var(--muted);flex:none;white-space:nowrap;margin-top:2px}
.pts-mp-badge.on{color:var(--acc);border-color:rgba(139,92,246,.45);background:var(--soft)}
.pts-mp-foot{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:12px 20px;border-top:1px solid var(--line);flex:none}
.pts-mp-foot .pts-spacer{flex:1;min-width:8px}
@keyframes ptsShake{0%,100%{transform:translateX(0)}25%{transform:translateX(-5px)}75%{transform:translateX(5px)}}
.pts-picker.flash{outline:2px solid var(--danger);outline-offset:2px;border-radius:12px}
.pts-table{width:100%;border-collapse:separate;border-spacing:0;font-size:12.4px}
.pts-table th{text-align:left;font-weight:650;color:var(--muted);padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap;background:var(--sur2)}
.pts-table td{padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top;word-break:break-word}
.pts-table tr:last-child td{border-bottom:0}
.pts-table tbody tr:hover{background:var(--sur2)}
.pts-tablewrap{border:1px solid var(--line);border-radius:14px;overflow-x:auto;overflow-y:hidden;background:var(--sur);margin-bottom:18px}
.pts-tablewrap .pts-table{min-width:100%}
/* 运行记录：时间压短、长文案限宽换行、提交数用数字强调，扫一眼就能看出「哪条真下了」 */
.pts-lgbar{display:flex;align-items:center;gap:8px;margin:-4px 0 14px}
.pts-lg-time{white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--muted);font-size:11.6px}
.pts-lg-sub{font-weight:650;color:var(--on);display:inline-block;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom}
.pts-lg-msg{display:inline-block;max-width:430px;line-height:1.55;color:var(--muted);word-break:break-word}
.pts-lg-num{white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--muted);font-size:11.8px}
.pts-lg-num b{font-size:13px;font-weight:750;color:var(--acc);margin-right:1px}
.pts-lg-num.zero b{color:var(--muted);font-weight:500;font-size:11.8px}
/* 已下载资源：按剧名分组，一行一部剧；点开看已下载集数 + 每条种子的详细规格 */
.pts-hit-list{display:flex;flex-direction:column;gap:10px;margin-bottom:18px}
.pts-hit{border:1px solid var(--line);border-radius:14px;background:var(--sur);overflow:hidden}
.pts-hit-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:11px 14px;cursor:pointer;user-select:none}
.pts-hit-row:hover{background:var(--sur2)}
.pts-hit-caret{display:inline-block;width:12px;flex:none;color:var(--muted);font-size:11px;transition:.15s}
.pts-hit.open .pts-hit-caret{transform:rotate(90deg)}
.pts-hit-name{font-weight:700;font-size:13.4px;color:var(--on)}
.pts-hit-meta{font-size:11.8px;color:var(--muted)}
.pts-hit-body{display:none;border-top:1px solid var(--line);padding:11px 14px 13px;background:var(--sur2)}
.pts-hit.open .pts-hit-body{display:block}
.pts-hit-eps{display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-bottom:10px;font-size:11.8px}
.pts-hit-ep{min-width:24px;text-align:center;padding:1.5px 6px;border-radius:7px;background:var(--soft);color:var(--acc);font-size:11.4px;font-weight:650;border:1px solid rgba(139,92,246,.22)}
.pts-hit-ep.pending{background:rgba(245,158,11,.16);color:var(--warn);border-color:rgba(245,158,11,.4)}
.pts-hit-row.static{cursor:default}
.pts-hit-row.static:hover{background:transparent}
.pts-dl-prog{height:6px;border-radius:999px;background:rgba(139,92,246,.13);overflow:hidden;margin-top:7px}
.pts-dl-prog>span{display:block;height:100%;background:linear-gradient(90deg,var(--acc),var(--acc2));transition:width .3s}
.pts-hit .pts-tablewrap{margin-bottom:0;background:var(--sur)}
.pts-hit-sub{display:block;font-size:11px;color:var(--muted);margin-top:2px}
/* 执行记录：按订阅归组，一行一个订阅（像文件夹），点开看该订阅每次执行的卡片 */
.pts-log-list{display:flex;flex-direction:column;gap:10px;margin-bottom:18px}
.pts-log{border:1px solid var(--line);border-radius:14px;background:var(--sur);overflow:hidden}
.pts-log-row{display:flex;align-items:center;gap:6px 8px;flex-wrap:wrap;padding:11px 14px;cursor:pointer;user-select:none}
.pts-log-row:hover{background:var(--sur2)}
.pts-log.open .pts-hit-caret{transform:rotate(90deg)}
.pts-log-body{display:none;border-top:1px solid var(--line);background:var(--sur2);padding:0 14px}
.pts-log.open .pts-log-body{display:block}
.pts-log-item{padding:10px 0;border-bottom:1px solid var(--line)}
.pts-log-item:last-child{border-bottom:0}
.pts-log-line{display:flex;align-items:center;gap:5px 10px;flex-wrap:wrap;font-size:11.8px;color:var(--muted)}
.pts-log-line .pts-lg-msg{max-width:none}
.pts-log-item > .pts-lg-msg{display:block;max-width:none;margin-top:6px;font-size:12px;line-height:1.65;word-break:break-word;overflow-wrap:anywhere}
.pts-log-chip{display:inline-flex;align-items:center;padding:1px 7px;border-radius:7px;background:var(--soft);color:var(--muted);font-size:11.4px;line-height:1.55;max-width:100%;word-break:break-word}
.pts-hit-items{display:flex;flex-direction:column}
.pts-hit-item{padding:10px 0;border-bottom:1px solid var(--line)}
.pts-hit-item:last-child{border-bottom:0}
.pts-hit-item-title{display:block;margin-top:5px;font-size:12px;line-height:1.55;color:var(--on);word-break:break-word;overflow-wrap:anywhere}
.pts-hit-item-spec{display:block;margin-top:3px;font-size:11.4px;line-height:1.55;color:var(--muted);word-break:break-word;overflow-wrap:anywhere}
.pts-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(348px,1fr));gap:12px}
.pts-group{grid-column:1/-1;display:flex;align-items:center;gap:9px;margin:6px 0 -4px;font-size:12px;font-weight:600;color:var(--muted);letter-spacing:.2px}
.pts-group::after{content:'';flex:1;height:1px;background:var(--line)}
.pts-group.ok{color:var(--ok)}
.pts-group.dim{opacity:.75}
/* 资源规格分层：分辨率一级、编码一级，缩进与字号逐层收一点 */
.pts-group.sub{font-size:11.4px;padding-left:10px;margin:2px 0 -6px;color:var(--acc);opacity:.9}
.pts-group.sub2{font-size:11px;padding-left:22px;margin:0 0 -8px;opacity:.8}
.pts-group.sub::after,.pts-group.sub2::after{opacity:.45}
.pts-group .pts-lane-all{display:flex;align-items:center;gap:4px;font-size:11px;font-weight:500;color:var(--acc);white-space:nowrap;cursor:pointer;opacity:.95}
.pts-group .pts-lane-all input{width:13px;height:13px;margin:0;cursor:pointer;accent-color:var(--acc)}
.pts-card{border:1px solid var(--line);border-radius:14px;background:var(--sur);padding:13px 14px;transition:.15s}
.pts-card:hover{border-color:rgba(139,92,246,.4)}
.pts-card.main{display:flex;gap:10px;align-items:flex-start}
.pts-card input[type=checkbox]{accent-color:var(--acc);margin-top:4px;flex:none}
.pts-check{display:flex;gap:9px;align-items:flex-start}
.pts-main{flex:1;min-width:0}
.pts-title{font-weight:650;word-break:break-all;font-size:13.6px}
.pts-sub{color:var(--muted);font-size:12px;word-break:break-all;margin-top:2px}
.pts-badges{display:flex;gap:5px;flex-wrap:wrap;margin:7px 0 0}
.pts-badge{font-size:10.8px;padding:1.5px 8px;border-radius:999px;background:var(--soft);color:var(--acc);font-weight:600}
.pts-badge.warn{background:rgba(220,38,38,.12);color:var(--danger)}
.pts-badge.ok{background:rgba(34,197,94,.14);color:var(--ok)}
.pts-badge.match{background:rgba(34,197,94,.2);color:var(--ok);box-shadow:inset 0 0 0 1px rgba(34,197,94,.5)}
.pts-badge.mid{background:rgba(245,158,11,.16);color:var(--warn)}
.pts-badge.tone{background:rgba(139,92,246,.14);color:var(--acc);box-shadow:inset 0 0 0 1px rgba(139,92,246,.28)}
.pts-meta{display:flex;gap:10px;flex-wrap:wrap;font-size:11.6px;color:var(--muted);margin-top:6px}
.pts-dot{width:4px;height:4px;border-radius:50%;background:currentColor;opacity:.5;display:inline-block;margin:0 2px}
/* 窄屏按可用宽度降列：5 一直留到 860px（笔记本半屏也还是 5 个），再窄才降 4/3/2，
   宁可变少也不让卡片被截掉一半 */
@media (max-width:860px){
  .pts-tasks{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media (max-width:700px){
  .pts-tasks{grid-template-columns:repeat(3,minmax(0,1fr))}
  .pts-epgrid{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media (max-width:520px){
  .pts-tasks{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
  .pts-epgrid{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:900px){
  .pts-form-body{grid-template-columns:1fr;overflow:auto}
  .pts-summary{border-left:0;border-top:1px solid var(--line)}
  .pts-grid2,.pts-grid3{grid-template-columns:1fr}
  .pts-ov{padding:0;align-items:flex-start}
  /* 手机上有地址栏/底部导航，100vh 会把表单顶部顶出视口（标题被裁一半）。
     改用 dvh（动态视口）让高度始终贴合真实可见区，头部标题完整显示。 */
  .pts-form{border-radius:0;max-height:100dvh;height:100dvh;width:100%}
  /* 窄屏头部更紧凑：标题/说明不竖排、按钮收窄，减少标头空隙 */
  .pts-form-head{padding:10px 13px;gap:8px;flex:none}
  .pts-form-title{font-size:14px;min-width:0}
  .pts-form-sub{font-size:11px;max-width:44vw;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .pts-form-head .pts-btn{padding:7px 11px;font-size:12.4px;flex:none}
  .pts-form-head .pts-btn svg{width:13px;height:13px}
}
`;

// 宿主注入的 api 是 axios 实例，baseURL 已是 /api/v1/，所以首选相对前缀
// "plugin/PtSubscriber/"（与 BrushFlow / CourseOrganizer 官方插件一致）。
const PREFIXES = ['plugin/PtSubscriber/', '/api/v1/plugin/PtSubscriber/', 'PtSubscriber/', ''];
const WEEKDAYS = [['mon', '周一'], ['tue', '周二'], ['wed', '周三'], ['thu', '周四'],
  ['fri', '周五'], ['sat', '周六'], ['sun', '周日']];
const WD_NAME = Object.fromEntries(WEEKDAYS);

const ICONS = {
  bolt: '<path d="M13 2 4.5 13.5H11l-1 8.5 8.5-11.5H12l1-8.5Z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  refresh: '<path d="M20.5 12a8.5 8.5 0 1 1-2.5-6M20.5 3.5v5h-5"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v4.8l3.2 1.9"/>',
  server: '<rect x="3.5" y="4" width="17" height="6.5" rx="2"/><rect x="3.5" y="13.5" width="17" height="6.5" rx="2"/><path d="M7.2 7.2h.01M7.2 16.8h.01"/>',
  download: '<path d="M12 3.5v11.5M7.5 10.5 12 15l4.5-4.5M5 20.5h14"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  trash: '<path d="M4 7h16M9.5 7V5h5v2M6.5 7l1 13h9l1-13"/>',
  edit: '<path d="M4 20h4l10-10-4-4L4 16v4Z"/><path d="m14.5 5.5 4 4"/>',
  play: '<path d="M8 5.5v13l10-6.5-10-6.5Z"/>',
  alert: '<path d="M12 4.5 21 20H3l9-15.5Z"/><path d="M12 10v4.2M12 17.2h.01"/>',
  ghost: '<path d="M5 20V9.5a7 7 0 0 1 14 0V20l-3.5-2.2L12 20l-3.5-2.2L5 20Z"/><path d="M9.5 10h.01M14.5 10h.01"/>',
  film: '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M8 4.5v15M16 4.5v15M3.5 12h17"/>',
  filter: '<path d="M4 5.5h16l-6.2 7.2v6.3l-3.6-2v-4.3L4 5.5Z"/>',
  save: '<path d="M5 4.5h10.5L19 8v11.5H5V4.5Z"/><path d="M8.5 4.5v5h6v-5M8.5 19.5v-5.5h7v5.5"/>',
  rewind: '<path d="M4 10a8 8 0 1 1 2 8.5"/><path d="M4 4.5V10h5.5"/>',
  bell: '<path d="M6 9.5a6 6 0 1 1 12 0c0 4.6 1.6 5.8 2.2 6.4H3.8c.6-.6 2.2-1.8 2.2-6.4Z"/><path d="M9.8 19a2.2 2.2 0 0 0 4.4 0"/>',
  importIn: '<path d="M12 3.5v9.5M8.2 9.2 12 13l3.8-3.8"/><path d="M4.5 15v4.5h15V15"/>',
  chevron: '<path d="m6 9.5 6 6 6-6"/>',
};

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

// 正则元字符转义，用于把认准作品名拼进匹配正则
function escapeRe(text) {
  return String(text || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// 片名「骨架」：去空格与常见分隔符、小写，用来判断两个名字是否同一个
function skeleton(text) {
  return String(text || '').replace(/[\s··\-_.()\[\]{}【】（）:：]+/g, '').toLowerCase();
}

/* ---------------- 资源 vs TMDB 认准作品：多要素比对 ----------------
   只比片名不够：《天下第一》(2005 剧集) 会跟《别装了，你就是天下第一》(2025)、
   《天下第一》(1983 电影)、《天下第一》(2021) 混成一片，全标「匹配」反而误导。
   这里逐项比：①片名是不是一个独立片名 ②年份 ③剧集/电影 ④集数 ⑤动画/真人。 */

// 资源名里的画质/来源/语言噪声，比对片名前先剥掉
const RES_NOISE_RE = /(\d{3,4}\s*[piPI]|[48]\s*K|2160|1080|720|WEB[-_. ]?DL|WEB[-_. ]?Rip|Blu[-_. ]?Ray|BDRip|DVDRip|HDTV|REMUX|x ?26[45]|H\.?26[45]|HEVC|AVC|AAC|E?AC3|DTS(?:-HD)?|FLAC|TrueHD|Atmos|HDR10?|10bit|60fps|高码|高帧|修复版?|国语|粤语|英语|日语|韩语|中字|简繁|繁體|简体|中文字幕|内嵌|外挂|全\s*\d{1,4}\s*集|更新至\s*\d{1,4}\s*集|完结|第[一二三四五六七八九十\d]+季|S\d{2}(?:E\d{2})?)/gi;

// 剥掉括号内容与画质标签，只留片名主体（用空格分段）
function resCore(text) {
  let s = String(text || '');
  s = s.replace(/\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）/g, ' ');
  s = s.replace(RES_NOISE_RE, ' ');
  s = s.replace(/[.\-_/|·,，、!！?？:：;；"'“”‘’《》]/g, ' ');
  return s.replace(/\s+/g, ' ').trim();
}

/* 片名比对：exact 独立片名 / loose 只有数字英文等附加 / wrapped 被别的汉字包着 / '' 没提到 */
function titleVerdict(item, title) {
  const want = skeleton(title);
  if (!want) return '';
  let best = '';
  for (const raw of [item.display_title, item.title, item.original_title]) {
    const core = resCore(raw);
    if (!core) continue;
    for (const seg of core.split(' ')) {
      if (!seg) continue;
      if (skeleton(seg) === want) return 'exact';
      if (seg.indexOf(title) >= 0) {
        const extra = seg.split(title).join('');
        // 《别装了，你就是天下第一》《我家孙子天下第一》：多出来的汉字说明是另一部作品
        if (/[\u4e00-\u9fff]/.test(extra)) { if (!best) best = 'wrapped'; }
        else if (best !== 'wrapped') best = 'loose';
      } else if (skeleton(seg).indexOf(want) >= 0) {
        if (best !== 'wrapped') best = 'loose';
      }
    }
    if (!best) {
      const sk = skeleton(core);
      if (sk === want) return 'exact';
      if (sk.indexOf(want) >= 0) best = 'loose';
    }
  }
  return best;
}

// 资源名里出现的年份（19xx / 20xx），排除 2160p 这类分辨率
function yearsIn(item) {
  const hay = [item.title, item.original_title, item.display_subtitle].filter(Boolean).join(' ');
  const out = [];
  const re = /(?:19|20)\d{2}/g;
  let m;
  while ((m = re.exec(hay))) {
    const y = parseInt(m[0], 10);
    if (y >= 1900 && y <= 2035 && !out.includes(y)) out.push(y);
  }
  return out;
}

// 资源「标称全集数」：全 35 集 / 更新至 12 集 / 35 集全。
// 分集（S01E05 / 第5集）不是「1 集全集」，由 singleEpIn 单独认集号：以前把
// S01E30 当成「1 集」，再拿去跟 TMDB 的「共 30 集」比，写出「同名但 1 集 ≠ 30 集」
// 这种不严谨的结论，其实它就是这部剧的第 30 集分集。
function epsIn(item) {
  const hay = [item.title, item.display_title, item.original_title, item.display_subtitle]
    .filter(Boolean).join(' ');
  let m = hay.match(/全\s*(\d{1,4})\s*集/) || hay.match(/更新至\s*(\d{1,4})\s*集/)
    || hay.match(/(\d{1,4})\s*集全/);
  return m ? parseInt(m[1], 10) : 0;
}

// 分集资源对应第几集：后端已解析的 episode 最准，其次 S01E30 / E30 / 第30集。
function singleEpIn(item) {
  const e = Number(item && item.episode);
  if (Number.isFinite(e) && e > 0) return e;
  const hay = [item.title, item.display_title, item.original_title, item.display_subtitle]
    .filter(Boolean).join(' ');
  const m = hay.match(/S\d{1,2}E(\d{1,4})/i)
    || hay.match(/(?:^|[^0-9A-Za-z])E(\d{1,4})(?![0-9])/i)
    || hay.match(/第\s*(\d{1,4})\s*集/);
  return m ? parseInt(m[1], 10) : 0;
}

// 集数范围：第19-20集 / 19-20集 / E01-E12 / S01E01-S01E12 / 1~30集。
// 站点常把几集合在一起发（「第19-20集」「全30集」），后端 parse_episode 认不出
// 单集号，前端必须能从描述文本兜底，否则整批资源全落进「其它结果」栏、排序也失效。
function rangeEpIn(item) {
  const hay = [item.title, item.display_title, item.original_title,
    item.display_subtitle, item.description].filter(Boolean).join(' ');
  const m = hay.match(/[sS]\d{1,2}[eE](\d{1,4})\s*[-~～至]\s*(?:[sS]\d{1,2}[eE])?(\d{1,4})(?!\d)/)
    || hay.match(/[eE][pP]?(\d{1,4})\s*[-~～至]\s*[eE]?[pP]?(\d{1,4})(?!\d)/i)
    || hay.match(/第?\s*(\d{1,4})\s*[-~～至]\s*(\d{1,4})\s*[集话話]/);
  if (!m) return [0, 0];
  const a = parseInt(m[1], 10), b = parseInt(m[2], 10);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return [0, 0];
  return [Math.min(a, b), Math.max(a, b)];
}

function textHay(it) {
  return [it && it.title, it && it.display_title, it && it.original_title,
    it && it.display_subtitle, it && it.description,
    ((it && it.badges) || []).join(' ')].filter(Boolean).join(' ');
}

// 一条资源对应第几集：结构化字段优先，其次单集文本，再其次范围型取最大集号，
// 最后「全30集」用标称总集数兜底。认不出的返回 0，排序时沉到最后。
function epOf(it) {
  const e = Number(it && it.episode);
  if (Number.isFinite(e) && e > 0) return e;
  const list = it && it.episodes;
  if (Array.isArray(list) && list.length) {
    const nums = list.map(Number).filter((n) => Number.isFinite(n) && n > 0);
    if (nums.length) return Math.max.apply(null, nums);
  }
  const single = singleEpIn(it);
  if (single) return single;
  const range = rangeEpIn(it);
  if (range[1]) return range[1];
  return epsIn(it) || 0;
}

// 资源形态：整季包 / 分集 / 认不出集数。
// 「全30集 / 30集全 / 更新至30集 / 全集 / 整季包 / Season Pack」都算全集，
// 单独一类恒在最前；「第19-20集」这种小合集按分集处理，用最大集号参与排序。
function shapeOf(it) {
  if (it.pack || (Array.isArray(it.episodes) && it.episodes.length > 1)) return 'pack';
  if (epsIn(it)) return 'pack';
  if (/全集|整季包|合集|complete|full[\s._-]*season|season[\s._-]*pack|boxset|box[\s._-]*set/i
    .test(textHay(it))) return 'pack';
  return epOf(it) ? 'ep' : 'other';
}

// 集号升序去重：连续 3 个及以上收成「1~3」，有缺号逐个列出（1,2,3,5 → 「1~3、5」），
// 漏了哪集一眼看得出，方便回去查是没下到还是刮削没认出来。
function epNums(eps) {
  const set = new Set();
  for (const x of (eps || [])) {
    const n = Number(x);
    if (Number.isFinite(n) && n > 0) set.add(Math.trunc(n));
  }
  return Array.from(set).sort((a, b) => a - b);
}
function epSeqText(eps, sep) {
  const nums = epNums(eps);
  if (!nums.length) return '';
  const parts = [];
  let i = 0;
  while (i < nums.length) {
    let j = i;
    while (j + 1 < nums.length && nums[j + 1] === nums[j] + 1) j++;
    if (j - i >= 2) parts.push(nums[i] + '~' + nums[j]);
    else for (let k = i; k <= j; k++) parts.push(String(nums[k]));
    i = j + 1;
  }
  return parts.join(sep || '、');
}
function epGapText(eps) {
  const nums = epNums(eps);
  if (nums.length < 2) return '';
  const have = new Set(nums);
  const miss = [];
  for (let n = nums[0]; n < nums[nums.length - 1]; n++) {
    if (!have.has(n)) miss.push(n);
  }
  if (!miss.length) return '';
  return '缺第 ' + epSeqText(miss) + ' 集';
}

// 一组资源覆盖的分集范围：一律从集号小到大排，整季包写「1~30 集」，
// 分集写「第 21~30 集」；中间有缺号就逐个列出（第 1~3、5 集）。
function epRange(rows) {
  const nums = [];
  let packOnly = rows.length > 0;
  for (const it of rows) {
    if (shapeOf(it) === 'pack') {
      const list = it.episodes;
      if (Array.isArray(list) && list.length) {
        for (const e of list) {
          const n = Number(e);
          if (Number.isFinite(n) && n > 0) nums.push(n);
        }
        continue;
      }
      // 后端没解析出 episodes 时，从「1~30集 / 全30集」文本补出覆盖范围
      const r = rangeEpIn(it);
      const total = epsIn(it);
      if (r[0] && r[1] && r[1] - r[0] <= 500) {
        for (let n = r[0]; n <= r[1]; n++) nums.push(n);
      } else if (total && total <= 500) {
        for (let n = 1; n <= total; n++) nums.push(n);
      } else {
        packOnly = false;
        const n = epOf(it);
        if (n) nums.push(n);
      }
    } else {
      packOnly = false;
      const n = epOf(it);
      if (n) nums.push(n);
    }
  }
  const seq = epSeqText(nums);
  if (!seq) return '';
  return packOnly ? `${seq} 集` : `第 ${seq} 集`;
}

// 色调 / 动态范围类型：SDR / HDR / HDR 60fps / 杜比视界 / 单 4K（只有分辨率、没标 HDR 类）。
// 站点常写「4K SDR」「4K 杜比视界」，后端 attrs.hdr 把杜比视界也算进 HDR，
// 所以先认最专的杜比视界，再认高帧率 HDR、普通 HDR、SDR，最后才是裸分辨率。
const TONE_ORDER = ['SDR', 'HDR', 'HDR 60fps', '杜比视界',
  '单 4K', '单 1080p', '单 720p', '未标注类型'];
const TONE_DV_RE = /dolby\s*vision|杜比视界|\bdovi\b|\bdv\b/i;
const TONE_HDR_RE = /hdr10\+?|\bhdr\b|\bhlg\b/i;
const TONE_SDR_RE = /\bsdr\b/i;
const TONE_60_RE = /60\s*fps|\b60p\b|高帧率/i;
function toneOf(it) {
  const attrs = (it && it.attrs) || {};
  const badges = (it && it.badges) || [];
  const hay = [it && it.title, it && it.display_title, it && it.original_title,
    it && it.display_subtitle, it && it.description, badges.join(' ')]
    .filter(Boolean).join(' ');
  const dv = TONE_DV_RE.test(hay);
  const fps = TONE_60_RE.test(hay) || (attrs.effects || []).includes('60fps');
  const hdr = TONE_HDR_RE.test(hay) || !!attrs.hdr;
  if (dv) return '杜比视界';
  if (hdr) return fps ? 'HDR 60fps' : 'HDR';
  if (fps) return 'HDR 60fps'; // 只标高帧率没写 HDR 的，也归到高帧率那一栏
  if (TONE_SDR_RE.test(hay)) return 'SDR';
  const res = specOf(it).res;
  if (res === '4K') return '单 4K';
  if (res === '1080p') return '单 1080p';
  if (res === '720p') return '单 720p';
  return '未标注类型';
}

// 分辨率 / 编码归类：优先用后端解析好的 attrs，其次徽章，最后兜底看标题文本。
// 找资源页按这几维再分层：1080p 一类、4K 一类，细到 H.265 / H.264，再细到色调类型。
function specOf(it) {
  const attrs = (it && it.attrs) || {};
  const badges = ((it && it.badges) || []).map((b) => String(b).toLowerCase());
  const hay = [it && it.title, it && it.display_title, it && it.original_title,
    it && it.display_subtitle, it && it.description, badges.join(' ')]
    .filter(Boolean).join(' ').toLowerCase();
  const resList = attrs.resolutions || [];
  let res = '其它规格';
  if (resList.includes('4k') || /2160p|\b4k\b|uhd/.test(hay) || badges.includes('4k')) res = '4K';
  else if (resList.includes('1080p') || /1080p/.test(hay) || badges.includes('1080p')) res = '1080p';
  else if (resList.includes('720p') || /720p/.test(hay) || badges.includes('720p')) res = '720p';
  const codecs = attrs.codecs || [];
  let codec = '其它编码';
  if (codecs.includes('h265') || /x[\s.]?265|h[\s.]?265|hevc/.test(hay) || badges.includes('h.265')) codec = 'H.265';
  else if (codecs.includes('h264') || /x[\s.]?264|h[\s.]?264|\bavc\b/.test(hay) || badges.includes('h.264')) codec = 'H.264';
  return { res, codec };
}

const RES_ORDER = ['1080p', '4K', '720p', '其它规格'];
const CODEC_ORDER = ['H.265', 'H.264', '其它编码'];

// 资源是剧集还是电影
function kindVerdict(item) {
  const cat = String(item.category || '');
  if (/电影|電影|movie/i.test(cat)) return 'movie';
  if (/电视剧|電視劇|剧集|連續劇|连续剧|series|tv/i.test(cat)) return 'series';
  const hay = [item.title, item.display_subtitle, item.original_title].filter(Boolean).join(' ');
  if (/全\s*\d{1,4}\s*集|更新至\s*\d{1,4}\s*集|第[一二三四五六七八九十\d]+季|S\d{2}(?:E\d{2})?/.test(hay)) return 'series';
  if (/电影|電影|剧场版|劇場版/.test(hay)) return 'movie';
  return '';
}

/* 逐项对比，返回 { level, notes }
   exact 五项都对得上 / near 同名但有关键要素不符 / other 同名其它作品 / none 没提到这个名字 */
function compareWork(item, meta) {
  if (!meta || !meta.title) return null;
  const t = titleVerdict(item, meta.title);
  if (!t) return { level: 'none', notes: [] };
  if (t === 'wrapped') return { level: 'other', notes: [] };

  const notes = [];
  const wantYear = parseInt(meta.year, 10) || 0;
  const years = yearsIn(item);
  if (wantYear && years.length && !years.includes(wantYear)) {
    const near = years.reduce((a, b) => (Math.abs(b - wantYear) < Math.abs(a - wantYear) ? b : a));
    notes.push(`${near} 年 ≠ ${wantYear}`);
  }
  const wantEps = parseInt(meta.total_eps, 10) || 0;
  const gotEps = epsIn(item);
  const singleEp = singleEpIn(item);
  if (wantEps && gotEps && gotEps !== wantEps && Math.abs(gotEps - wantEps) > Math.max(2, wantEps * 0.1)) {
    // 只有「标称全集数」对不上才算不符；分集只写覆盖到第几集，不说集数对不上
    notes.push(`标称 ${gotEps} 集 ≠ 共 ${wantEps} 集`);
  } else if (wantEps && !gotEps && singleEp > wantEps) {
    notes.push(`第 ${singleEp} 集超出共 ${wantEps} 集`);
  }
  const gotKind = kindVerdict(item);
  if (meta.kind && gotKind && gotKind !== meta.kind) {
    notes.push(gotKind === 'movie' ? '是电影不是剧集' : '是剧集不是电影');
  }
  const wordy = [item.title, item.display_subtitle].filter(Boolean).join(' ');
  if (meta.is_anim === false && /动画|动漫|卡通/.test(wordy)) notes.push('标了动画（认准是真人）');
  if (meta.is_anim === true && /真人/.test(wordy)) notes.push('标了真人（认准是动画）');

  return notes.length ? { level: 'near', notes } : { level: 'exact', notes: [] };
}

// 卡片上的比对结论标签
function matchBadge(cmp) {
  if (!cmp) return null;
  if (cmp.level === 'exact') return { text: '✓ 匹配认准作品', cls: 'match' };
  if (cmp.level === 'near') return { text: '要素不符：' + cmp.notes.join('，'), cls: 'mid' };
  if (cmp.level === 'other') return { text: '同名其它作品', cls: 'warn' };
  return null;
}

function iconEl(name, size) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', size || 16);
  svg.setAttribute('height', size || 16);
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.75');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('class', 'pts-ico');
  svg.innerHTML = ICONS[name] || '';
  return svg;
}

function field(label, control, hint) {
  const wrap = el('label', 'pts-f');
  wrap.append(el('span', '', label), control);
  if (hint) wrap.append(el('div', 'pts-muted', hint));
  return wrap;
}

function textInput(value, type, placeholder) {
  const node = el('input', 'pts-in');
  node.type = type || 'text';
  node.value = value === undefined || value === null ? '' : String(value);
  if (placeholder) node.placeholder = placeholder;
  return node;
}

/* 保存目录：输入框 + 历史下拉。
   在「找资源」或订阅里填过一次的目录会被记住（后端也存），下次直接带默认值；
   只有一个目录就静默用，多个目录时自动弹出让用户选，免得手打错一个字符
   （「观影」打成「观察」）就下到别的目录去了。 */
let pathPromptedOnce = false;   // 一次打开只自动弹一次，别反复挡表单
function savePathInput(value, placeholder, paths, opts) {
  opts = opts || {};
  const wrap = el('div', 'pts-path');
  const input = textInput(value, 'text', placeholder);
  const btn = el('button', 'pts-path-btn');
  btn.type = 'button';
  btn.title = '从历史目录里选';
  btn.append(iconEl('chevron', 14));
  const menu = el('div', 'pts-path-menu');
  wrap.append(input, btn, menu);

  const items = () => {
    const list = typeof paths === 'function' ? paths() : (paths || []);
    return (list || []).map((p) => String(p || '').trim()).filter(Boolean);
  };
  const close = () => wrap.classList.remove('open');
  const paint = () => {
    menu.innerHTML = '';
    const list = items();
    if (!list.length) {
      menu.append(el('div', 'pts-path-note',
        '还没有记录：这里填一次（填目录名或完整路径都行），下次就能直接选。'));
      return;
    }
    for (const p of list) {
      const row = el('button', 'pts-path-item' + (p === input.value.trim() ? ' on' : ''), p);
      row.type = 'button';
      // 先 preventDefault，避免 input 失焦时菜单先关了导致点不中
      row.addEventListener('mousedown', (ev) => ev.preventDefault());
      row.addEventListener('click', () => { input.value = p; close(); input.focus(); });
      menu.append(row);
    }
  };
  const open = () => { paint(); wrap.classList.add('open'); };
  btn.addEventListener('click', () => {
    if (wrap.classList.contains('open')) close(); else open();
  });
  input.addEventListener('focus', () => { if (items().length) open(); });
  input.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') close(); });
  document.addEventListener('mousedown', (ev) => {
    if (!wrap.contains(ev.target)) close();
  });
  // 多个目录时自动把选择列表弹出来一次：用户不用去找那个箭头
  if (opts.autoOpen && items().length > 1 && !pathPromptedOnce) {
    pathPromptedOnce = true;
    setTimeout(() => { if (!wrap.classList.contains('open')) open(); }, 120);
  }
  return { node: wrap, input };
}

function select(options, value) {
  const node = el('select', 'pts-in');
  for (const opt of options || []) {
    const o = el('option', '', opt.label);
    o.value = opt.value;
    if (String(opt.value) === String(value)) o.selected = true;
    node.append(o);
  }
  return node;
}

function button(text, onClick, cls) {
  const node = el('button', 'pts-btn ' + (cls || ''), text);
  node.type = 'button';
  if (onClick) node.addEventListener('click', onClick);
  return node;
}

/* ---------------- TMDB 候选选择 ----------------
   输入名字时列出同名作品（标年份/动画·真人/季数/总集数），点一行锁定，
   选中后自动收起成一行，点这一行或「更换」再展开。订阅表单与「找资源」共用。 */
function metaLine(it) {
  const bits = [];
  if (it.year) bits.push(it.year);
  bits.push(it.kind === 'movie' ? '电影' : '剧集');
  // 同名作品最常混的就是动漫版和真人版，这里直接标出来
  if (it.is_anim) bits.push('动画');
  else if (it.kind !== 'movie') bits.push('真人');
  else if ((it.genres || []).length) bits.push(it.genres[0]);
  if (it.kind !== 'movie') {
    bits.push((it.season_count || 0) > 1 ? (it.season_count + ' 季') : '1 季');
  }
  if (it.total_eps) bits.push('共 ' + it.total_eps + ' 集');
  return bits.join(' · ');
}

function animPill(it) {
  // 类型还没查回来时不瞎标，避免编辑一打开就闪一下错的标签
  if (typeof it.is_anim !== 'boolean') return null;
  if (it.kind === 'movie' && !it.is_anim) return null;
  return el('span', 'pts-pill ' + (it.is_anim ? 'anim' : 'real'), it.is_anim ? '动画' : '真人');
}

function posterThumb(it) {
  if (it.poster_url) {
    const im = el('img', 'pts-pick-img');
    im.src = it.poster_url;
    im.alt = '';
    im.loading = 'lazy';
    im.addEventListener('error', () => im.replaceWith(el('div', 'pts-pick-img')));
    return im;
  }
  return el('div', 'pts-pick-img');
}

function createMetaPicker(cfg) {
  const input = cfg.input;
  const request = typeof cfg.request === 'function' ? cfg.request : () => Promise.resolve(null);
  const kindOf = typeof cfg.kind === 'function' ? cfg.kind : () => 'series';
  const onPick = typeof cfg.onPick === 'function' ? cfg.onPick : () => {};
  const box = el('div', 'pts-pick');
  box.style.display = 'none';

  let picked = cfg.initial || null;
  let rows = picked ? [picked] : [];
  let count = rows.length;      // 同名候选数量，摘要里提示「另有 N 个同名」
  let open = false;             // 候选列表是否展开（选中后自动收起成一行）
  let note = '';
  let loading = false;
  let seq = 0;
  let timer = null;

  function pickNote(list) {
    if (list.length > 1) {
      return 'TMDB 有 ' + list.length + ' 个同名作品，默认第 1 个；选错会下错片，点一行就锁定';
    }
    return 'TMDB 只匹配到 1 个作品，已自动选中';
  }

  function choose(it) {
    picked = it;
    open = false;   // 选完就收起，只留一行摘要
    paint();
    onPick(picked, false);
  }

  function pickRowNode(it) {
    const on = !!picked && picked.tmdb_id === it.tmdb_id;
    const row = el('div', 'pts-pick-row' + (on ? ' on' : ''));
    row.append(posterThumb(it));
    const t = el('div', 'pts-pick-t');
    t.append(el('b', '', it.meta_title || ''));
    t.append(el('div', 'pts-pick-m', metaLine(it)));
    row.append(t);
    const pill = animPill(it);
    if (pill) row.append(pill);
    if (on) row.append(el('span', 'pts-pill ok', '已选'));
    row.title = on ? '当前已选；点「收起」把它折起来' : '点这一行就用这个 TMDB 作品';
    row.addEventListener('click', () => choose(it));
    return row;
  }

  // 收起态：一行摘要 + 「更换」，点哪儿都能重新展开
  function paintPicked() {
    const it = picked;
    const row = el('div', 'pts-pick-min');
    row.title = '点一下展开候选，换别的同名作品';
    row.append(posterThumb(it));
    const t = el('div', 'pts-pick-t');
    t.append(el('b', '', it.meta_title || input.value.trim()));
    t.append(el('div', 'pts-pick-m', metaLine(it)));
    row.append(t);
    const pill = animPill(it);
    if (pill) row.append(pill);
    const swap = el('span', 'pts-pick-swap');
    swap.append(iconEl('search', 12), el('span', '', count > 1 ? '更换（' + count + '）' : '更换'));
    row.append(swap);
    row.addEventListener('click', openList);
    box.append(row);
  }

  function openList() {
    open = true;
    paint();
    // 只拉到当前那条时（编辑刚打开），重新拉一次才有全部同名
    if (rows.length <= 1) lookup(picked && picked.tmdb_id);
  }

  function paint() {
    box.innerHTML = '';
    if (loading) {
      box.className = 'pts-pick';
      box.style.display = '';
      const head = el('div', 'pts-pick-h');
      head.append(iconEl('search', 13), el('span', '', '正在 TMDB 识别「' + input.value.trim() + '」…'));
      box.append(head);
      return;
    }
    if (!picked && !rows.length) { box.style.display = 'none'; return; }
    box.style.display = '';
    box.className = 'pts-pick' + (open ? '' : ' min');
    if (!open && picked) { paintPicked(); return; }

    const head = el('div', 'pts-pick-h');
    const txt = el('span', '', note || '');
    txt.style.flex = '1';
    txt.style.minWidth = '0';
    head.append(iconEl('search', 13), txt);
    const fold = el('button', 'pts-pick-collapse', '收起');
    fold.type = 'button';
    fold.title = '收起候选，只留已选那一条';
    fold.addEventListener('click', (e) => { e.stopPropagation(); open = false; paint(); });
    head.append(fold);
    box.append(head);

    if (!rows.length) {
      const empty = el('div', 'pts-pick-row');
      empty.append(el('div', 'pts-pick-t', cfg.emptyText || '没有匹配到作品，先照名字保存也行；之后卡片上点「同步海报」可以重试'));
      box.append(empty);
      return;
    }
    for (const it of rows) box.append(pickRowNode(it));
  }

  async function lookup(preferId) {
    const q = input.value.trim();
    seq += 1;
    const my = seq;
    if (!q) {
      picked = null; rows = []; count = 0; open = false; loading = false;
      box.style.display = 'none';
      onPick(null, true);
      return;
    }
    loading = true;
    paint();
    let r = null;
    try {
      r = await request('GET', 'meta/search?name=' + encodeURIComponent(q)
        + '&kind=' + encodeURIComponent(kindOf()));
    } catch (e) {
      r = null;
    }
    if (my !== seq) return;   // 已被更新的查询取代，交给它收尾
    loading = false;
    const items = (r && r.items) || [];
    rows = items;
    count = items.length;
    if (!items.length) {
      picked = null;
      note = (r && r.message) || 'TMDB 没找到同名作品，先照名字用也行';
      open = true;
      paint();
      onPick(null, true);
      return;
    }
    // 编辑已有订阅时保住原来那条；输入改了（与新名字不再是同一个）就按新候选重新选
    const keepOld = picked && picked.tmdb_id
      && (!preferId ? skeleton(picked.meta_title) === skeleton(q) : true);
    const want = preferId || (keepOld ? picked.tmdb_id : 0);
    const hit = items.filter((x) => x.tmdb_id === want)[0];
    picked = hit || items[0];
    note = hit
      ? ('当前已选「' + (hit.meta_title || '') + '」' + metaLine(hit) + '；点其它行切换')
      : pickNote(items);
    paint();
    onPick(picked, true);
  }

  function schedule() {
    open = true;   // 改名字/切类型意味着要重新选，先展开
    clearTimeout(timer);
    timer = setTimeout(lookup, 650);
  }
  input.addEventListener('input', schedule);

  if (picked) {
    // 已有关联时先收起成一行，后台静默把同名候选拉回来
    open = false;
    paint();
    setTimeout(() => lookup(picked.tmdb_id), 80);
  }

  return {
    node: box,
    get current() { return picked; },
    get count() { return count; },
    reload: schedule,
    open: openList,
  };
}

function unwrap(res) {
  if (!res) return null;
  return res.data !== undefined ? res.data : res;
}

function fmtSize(value) {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!isFinite(n)) return String(value);
  return n >= 1 ? n.toFixed(2) + ' GB' : (n * 1024).toFixed(0) + ' MB';
}

function numOrNull(node) {
  const v = String(node.value || '').trim();
  return v === '' ? null : Number(v);
}

/* 日期差（天）：dayDiff('2026-11-21','2026-11-22') === 1。
   只按 UTC 算术，避免本地时区把日期算偏一天。 */
function dayDiff(from, to) {
  const ms = (text) => {
    const p = String(text || '').slice(0, 10).split('-');
    if (p.length !== 3) return NaN;
    return Date.UTC(Number(p[0]), (Number(p[1]) || 1) - 1, Number(p[2]) || 1);
  };
  const a = ms(from);
  const b = ms(to);
  if (!isFinite(a) || !isFinite(b)) return 0;
  return Math.round((b - a) / 86400000);
}

// 2026-11-21 → 11月21日。以前写成 11/21，和「11 集 / 21 集」长得一样，看的人会懵
function shortDay(text) {
  const s = String(text || '').slice(0, 10);
  if (s.length !== 10 || s[4] !== '-') return s;
  return Number(s.slice(5, 7)) + '月' + Number(s.slice(8, 10)) + '日';
}

// 2026-11-21 → 2026年11月21日（配置摘要里用全称，不会和集数混淆）
function longDay(text) {
  const s = String(text || '').slice(0, 10);
  if (s.length !== 10 || s[4] !== '-') return s;
  return s.slice(0, 4) + '年' + Number(s.slice(5, 7)) + '月' + Number(s.slice(8, 10)) + '日';
}

// TM 播出的前一天是周几（YYYY-MM-DD → 'mon'..'sun'）；日期无效返回 ''
function prevDayWeekday(text) {
  const s = String(text || '').slice(0, 10);
  if (s.length !== 10 || s[4] !== '-') return '';
  const d = new Date(Date.UTC(Number(s.slice(0, 4)), Number(s.slice(5, 7)) - 1, Number(s.slice(8, 10)) - 1));
  if (isNaN(d.getTime())) return '';
  return ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'][d.getUTCDay()];
}

function scheduleText(mode, time, weekday, interval) {
  if (mode === 'interval') return `每隔 ${Number(interval) || 120} 分钟到站点搜一次`;
  const t = time || '19:00';
  if (mode === 'weekly') return `每${WD_NAME[weekday] || '周一'} ${t} 到勾选站点搜资源`;
  return `每天 ${t} 到勾选站点搜资源`;
}

function sectionTitle(text) {
  const wrap = el('div', 'pts-sec-h');
  wrap.append(el('h4', '', text));
  return wrap;
}

function isDark() {
  const cls = document.documentElement.className + ' ' + document.body.className;
  if (/\b(dark|theme--dark|v-theme--dark)\b/.test(cls)) return true;
  try {
    const bg = getComputedStyle(document.body).backgroundColor || '';
    const m = bg.match(/\d+(\.\d+)?/g);
    if (m && m.length >= 3) {
      const [r, g, b] = m.map(Number);
      if (r + g + b > 0) return (r * 0.299 + g * 0.587 + b * 0.114) < 128;
    }
  } catch (_) { /* 忽略 */ }
  return false;
}

export function mountUI(root, api, opts) {
  // wall：侧栏「定时订阅下载」入口，只渲染任务墙
  // search：侧栏「找资源」入口，独立一页，只渲染找资源面板（不用先选订阅）
  // logs：侧栏「运行记录」入口，独立一页，只渲染运行记录（下载中 / 待入库 / 已下载资源）
  // 三者都不带 tabbar —— 各有自己的侧栏入口，页面里再放 tab 纯属重复
  const wallOnly = !!(opts && opts.mode === 'wall');
  const searchOnly = !!(opts && opts.mode === 'search');
  const logsOnly = !!(opts && opts.mode === 'logs');
  root.innerHTML = '';
  root.classList.add('pts-root');
  root.classList.toggle('pts-dark', isDark());
  const style = el('style');
  style.textContent = CSS;
  root.append(style);

  const state = {
    options: null, subs: [], logs: [], hits: [], downloading: [], selfaddDone: [], logDays: 3,
    result: null, selected: new Set(), probe: null,
    tab: searchOnly ? 'search' : (logsOnly ? 'logs' : 'subs'), prefix: null,
    // 任务墙分区：active=订阅中，done=已完结（归档记录，不再补搜）
    viewTab: 'active',
    searchedMeta: null,   // 找资源页：搜索时 TMDB 认准的作品（用于给结果标注是否对得上）
    onlyMatch: false,     // 找资源页：只显示真正对得上认准作品的那些
    resultSort: 'ep_desc', // 找资源页：默认最新集在前，一集一集排
    resultGroup: 'spec',  // 找资源页：默认全集一类 + 分辨率×编码一栏一栏
    resultLane: '',       // 找资源页：栏优先，选中哪个规格栏就整栏提到最前（栏内排序不变）
  };
  let activeOverlay = null;

  // 找资源从「插件页里的一个 tab」搬到侧栏独立入口，所以页面里只剩订阅任务和运行记录
  // v1.10.88 固定设置独立成第三个标签页，不再藏在运行记录里
  const tabs = [['subs', '订阅任务'], ['logs', '运行记录'], ['defs', '固定设置']];
  const panels = {};

  const head = el('div', 'pts-head');
  const logo = el('div', 'pts-logo');
  logo.append(iconEl(searchOnly ? 'search' : (logsOnly ? 'clock' : 'bolt'), 20));
  const headMid = el('div', 'pts-head-mid');
  headMid.append(el('h2', '', searchOnly ? '找资源' : (logsOnly ? '运行记录' : '定时订阅下载')),
    el('p', '', searchOnly
      ? '到站点找资源 · 搜到勾选就能下，不用先建任务'
      : (logsOnly
        ? '下载中 · 待入库 · 已下载资源，不用先点进插件页再切 tab'
        : (wallOnly
          ? '任务墙 · 按 TMDB 推荐更新时间到指定站点搜资源'
          : '按 TMDB 推荐更新时间到指定站点搜资源，也可自己定每天/每周几点'))));
  // 版本角标：界面长得不对时先看这里，确认浏览器是不是还在用旧缓存
  const verTag = el('span', 'pts-ver', 'v' + UI_VERSION);
  verTag.title = '界面版本；如果不是最新版，按 Ctrl+F5 强制刷新';
  headMid.append(verTag);
  // QQ 图片链路自检角标：破图时先分清「补丁没装」还是「素材上传失败」
  const qqTag = el('span', 'pts-ver', 'QQ图片·检测中');
  headMid.append(qqTag);
  state.qqTag = qqTag;
  function refreshQqTag() {
    const qi = (state.probe || {}).qq_image;
    if (!qi) return;
    qqTag.textContent = qi.patched ? 'QQ图片·素材库已启用' : 'QQ图片·补丁未启用';
    qqTag.title = `素材缓存 ${qi.cache || 0} 张`
      + (qi.last_error ? `；最近失败：${qi.last_error}` : '')
      + (qi.has_method ? '' : '；当前 MP 的 QQBot 缺少 _format_message_markdown');
  }
  const btnRefresh = el('button', 'pts-icon-btn');
  btnRefresh.type = 'button';
  btnRefresh.title = '刷新';
  btnRefresh.append(iconEl('refresh', 16));
  btnRefresh.addEventListener('click', () => boot());

  // 兜底：如果 MP 前端没把 nav_key=search 那条挂到左侧导航（老版本只认第一个入口），
  // 任务墙右上角留一个放大镜，点一下原地切到找资源页，功能不至于整个消失。
  // 左侧已经有「找资源」入口时，这个按钮不额外占工具条，只在任务墙顶部出现一次。
  function selfDispose() {
    if (activeOverlay) activeOverlay.remove();
    root.innerHTML = '';
  }
  let btnToSearch = null;
  if (wallOnly) {
    btnToSearch = el('button', 'pts-icon-btn');
    btnToSearch.type = 'button';
    btnToSearch.title = '找资源：到站点搜片，搜到直接下';
    btnToSearch.append(iconEl('search', 16));
    btnToSearch.addEventListener('click', () => {
      selfDispose();
      mountUI(root, api, { mode: 'search' });
    });
  }
  head.append(logo, headMid);
  if (btnToSearch) head.append(btnToSearch);
  head.append(btnRefresh);
  root.append(head);

  let tabbar = null;
  if (wallOnly || searchOnly || logsOnly) {
    // 侧栏全页入口：一个页面只放一块面板（任务墙 / 找资源 / 运行记录），省掉 tabbar
    const p = el('div', 'pts-panel active');
    if (searchOnly) panels.search = p;
    else if (logsOnly) panels.logs = p;
    else panels.subs = p;
    root.append(p);
  } else {
    tabbar = el('div', 'pts-tabs');
    for (const [key, label] of tabs) {
      const b = button(label, () => switchTab(key), 'pts-tab' + (key === state.tab ? ' active' : ''));
      b.dataset.tab = key;
      tabbar.append(b);
    }
    root.append(tabbar);
    for (const [key] of tabs) {
      const p = el('div', 'pts-panel' + (key === state.tab ? ' active' : ''));
      panels[key] = p;
      root.append(p);
    }
  }

  function switchTab(key) {
    if (!tabbar) return;
    state.tab = key;
    for (const b of tabbar.children) b.classList.toggle('active', b.dataset.tab === key);
    for (const [k, p] of Object.entries(panels)) p.classList.toggle('active', k === key);
    // 切到运行记录立刻拉一次最新的下载器进度，不用等下一轮轮询
    if (key === 'logs') refreshLogsQuiet(true);
  }

  function banner(panel, text, kind) {
    const box = el('div', 'pts-banner' + (kind === 'bad' ? ' bad' : ''));
    box.append(iconEl('alert', 15), el('div', '', text));
    panel.prepend(box);
    return box;
  }

  function axios() {
    if (api && typeof api.get === 'function') return api;
    const headers = () => {
      const token = localStorage.getItem('token') || localStorage.getItem('access_token') || '';
      return token ? { Authorization: 'Bearer ' + token } : {};
    };
    return {
      get: (url) => fetch(url, { headers: headers() }).then((r) => r.json()),
      post: (url, body) => fetch(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...headers() },
        body: JSON.stringify(body || {}),
      }).then((r) => r.json()),
    };
  }

  const client = axios();

  async function call(method, path, body) {
    const prefixes = state.prefix ? [state.prefix] : PREFIXES;
    let lastErr = null;
    for (const p of prefixes) {
      try {
        const res = method === 'GET'
          ? await client.get(p + path)
          : await client.post(p + path, body || {});
        const data = unwrap(res);
        if (data && typeof data === 'object') {
          state.prefix = p;
          return data;
        }
      } catch (err) { lastErr = err; }
    }
    throw lastErr || new Error('插件接口不可用');
  }

  // 首块面板：任务墙/订阅页是 subs，找资源独立页是 search
  const homePanel = () => panels.subs || panels.search || panels.logs;

  async function boot() {
    try {
      if (!state.prefix) {
        for (const p of PREFIXES) {
          try {
            const data = unwrap(await client.get(p + 'probe'));
            if (data && data.ok === true) { state.prefix = p; state.probe = data; break; }
          } catch (_) { /* 试下一个前缀 */ }
        }
      } else {
        try { state.probe = unwrap(await client.get(state.prefix + 'probe')); } catch (_) { /* 忽略 */ }
      }
      if (!state.prefix) {
        homePanel().innerHTML = '';
        banner(homePanel(), '插件接口未就绪：请确认插件已启用，并在 MoviePilot 里重新打开本页。', 'bad');
        return;
      }
      refreshQqTag();
      // 找资源页只要站点/下载器配置，订阅和日志都不需要（少两次查询）
      // 运行记录页只要配置 + 日志，不用查订阅列表（少一次查询）
      if (searchOnly) {
        state.options = await call('GET', 'options');
      } else if (logsOnly) {
        const [options, logs] = await Promise.all([
          call('GET', 'options'), call('GET', 'logs?live=0'),
        ]);
        state.options = options;
        state.logs = logs.logs || [];
        state.hits = logs.hits || [];
        state.downloading = logs.downloading || [];
        state.selfaddDone = logs.selfadd_done || [];
        state.logDays = Number(logs.log_days) || 3;
      } else {
        // v1.10.150：首屏用 logs?live=0 只读本地台账（毫秒级），不等下载器实时查询。
        // 下载器连不上时实时查询一次要等 8 秒超时，以前首屏要 20 秒才出水。
        // 首屏画完后再后台补一次带实时进度的 logs，拿到「下载中」进度再静默重画。
        const [options, subs, logs] = await Promise.all([
          call('GET', 'options'), call('GET', 'subs'), call('GET', 'logs?live=0'),
        ]);
        state.options = options;
        state.subs = subs.items || [];
        state.logs = logs.logs || [];
        state.hits = logs.hits || [];
        state.downloading = logs.downloading || [];
        state.selfaddDone = logs.selfadd_done || [];
        state.logDays = Number(logs.log_days) || 3;
      }
      renderAll();
      // 首屏已出水，下载器实时状态放后台补（不挡渲染，也不会让首屏转圈）
      if (!searchOnly) setTimeout(() => { refreshLogsQuiet(true); }, 0);
    } catch (err) {
      homePanel().innerHTML = '';
      banner(homePanel(), '加载失败：' + (err && err.message ? err.message : String(err)), 'bad');
    }
  }

  function renderAll() {
    if (searchOnly) { renderSearch(panels.search); return; }
    if (logsOnly) { renderLogs(); return; }
    renderSubs();
    if (!wallOnly) { renderLogs(); renderDefs(); }
  }

  async function reloadSubs() {
    const data = await call('GET', 'subs');
    state.subs = data.items || [];
    renderSubs();
  }

  async function reloadAll() {
    // 找资源独立页不重画自己：刚搜出来的列表不能因为下完一条就被清掉
    if (searchOnly) return;
    // 运行记录独立页：只拉日志重画这一块，不查订阅、不碰其它面板
    if (logsOnly) {
      const logs = await call('GET', 'logs?live=0');
      state.logs = logs.logs || [];
      state.hits = logs.hits || [];
      state.downloading = logs.downloading || [];
      state.selfaddDone = logs.selfadd_done || [];
      state.logDays = Number(logs.log_days) || 3;
      renderLogs();
      setTimeout(() => { refreshLogsQuiet(true); }, 0);
      return;
    }
    // 任务墙模式只创建了 subs 面板，没有 logs 面板。以前这里无条件拉日志并
    // renderLogs()，会去写 undefined.innerHTML —— 下载明明成功了，前端却弹「执行失败」。
    const [subs, logs] = await Promise.all([
      call('GET', 'subs'),
      wallOnly ? Promise.resolve(null) : call('GET', 'logs?live=0'),
    ]);
    state.subs = subs.items || [];
    if (logs) {
      state.logs = logs.logs || [];
      state.hits = logs.hits || [];
      state.downloading = logs.downloading || [];
      state.selfaddDone = logs.selfadd_done || [];
      state.logDays = Number(logs.log_days) || 3;
    }
    renderSubs();
    if (!wallOnly) { renderLogs(); renderDefs(); }
    // 同样后台补实时下载状态，不阻塞操作后的界面更新
    if (!wallOnly) setTimeout(() => { refreshLogsQuiet(true); }, 0);
  }

  // 后台自动刷新：下载完 → 做种 → 转移 → 媒体库同步，插件里一直在变，
  // 但用户不会一直点刷新。每 45 秒静默拉一次卡片数据，真有变化才重画（不打断操作、不跳动）。
  function subsSignature(list) {
    return JSON.stringify((list || []).map((s) => [s.id, s.enabled, s.lib_in, s.lib_count,
      s.done_eps, s.scope_done, s.next_run_at, s.last_run_at, s.poster_url, s.last_status,
      s.archived, s.dl_state]));
  }
  let tickBusy = false;
  async function autoRefresh() {
    if (tickBusy || activeOverlay || document.hidden || !state.prefix) return;
    // 只有停在任务墙/订阅任务时才轮询；在找资源页打字不打扰
    if (state.tab !== 'subs') return;
    tickBusy = true;
    try {
      const data = await call('GET', 'subs');
      const next = data.items || [];
      if (subsSignature(next) === subsSignature(state.subs)) return;
      state.subs = next;
      renderSubs();
    } catch (_) { /* 网络抖一下不提示，下一轮再来 */ } finally { tickBusy = false; }
  }
  setInterval(autoRefresh, 45000);

  // 运行记录页自动刷新（v1.10.158）：停在运行记录页时**每个分类**（下载中 / 待入库 /
  // 已下载资源 / 全部 / 有下载 / 出错）都每 5 秒静默拉一次，内容真变了才重画——
  // 进度在走、入库完成移出待入库、自添「入库完毕」、执行记录新增都自动出现，不用手动点刷新。
  // 以前只在「下载中」有记录时才轮询：下载中为 0 时停在待入库 / 已下载页面根本不更新。
  function logsTickSig(logs, hits, downloading, selfaddDone) {
    return JSON.stringify([
      (logs || []).map((l) => [l.at || '', l.status || '', l.submitted || 0,
        l.note || '', l.target || '', (l.message || '').length]),
      (hits || []).map((h) => [h.dedup_key || h.hash || h.title || '',
        (h.landed_eps || []).join(','), h.landed ? 1 : 0]),
      (downloading || []).map((h) => [h.dedup_key || h.hash || h.title || '',
        h.live_state || '', h.live_progress, h.live_eps || '',
        h.ingest_tries || 0, h.ingest_state || '', h.ingest_msg || '']),
      // v1.10.152：自添「入库完毕」变化（新增 / 移出待入库）也要触发重画
      (selfaddDone || []).map((d) => [d.hash || d.dedup_key || '',
        d.done_at || d.at || '']),
    ]);
  }
  let logsBusy = false;
  async function refreshLogsQuiet(force) {
    if (logsBusy || activeOverlay || document.hidden || !state.prefix) return;
    if (wallOnly || searchOnly || !panels.logs) return;
    if (!force && state.tab !== 'logs') return;
    logsBusy = true;
    try {
      const logs = await call('GET', 'logs');
      const next = { logs: logs.logs || [], hits: logs.hits || [],
                     downloading: logs.downloading || [],
                     selfaddDone: logs.selfadd_done || [] };
      if (!force
          && logsTickSig(next.logs, next.hits, next.downloading, next.selfaddDone)
          === logsTickSig(state.logs, state.hits, state.downloading, state.selfaddDone)) return;
      state.logs = next.logs;
      state.hits = next.hits;
      state.downloading = next.downloading;
      state.selfaddDone = next.selfaddDone;
      state.logDays = Number(logs.log_days) || state.logDays || 3;
      renderLogs();
    } catch (_) { /* 网络抖一下不提示，下一轮再来 */ } finally { logsBusy = false; }
  }
  setInterval(() => {
    // v1.10.158：不再只在「下载中」非空时才轮询——待入库 / 已下载资源 / 全部 / 出错
    // 各分类在运行记录页停留时也每 5 秒自动刷新一次（refreshLogsQuiet 内部已判
    // 当前是否在运行记录页、页面是否可见、是否有弹窗遮挡，内容没变不重画）。
    refreshLogsQuiet(false);
  }, 5000);

  // ---------------------------------------------------------- 从 MP 导入订阅
  /* 把 MoviePilot 自带的订阅复制成本插件任务。
     用户原话：「mp 里面订阅了的弄一个可以复制到插件里面的，然后删除 mp 里面订阅的，这样方便点」。
     流程：读 MP subscribe 表 → 勾选 → 导入（可同时删掉 MP 那条）。 */
  async function openMpImport() {
    if (activeOverlay) activeOverlay.remove();
    const ov = el('div', 'pts-ov' + (root.classList.contains('pts-dark') ? ' pts-dark' : ''));
    const box = el('div', 'pts-form');
    box.style.width = 'min(780px,100%)';

    const head = el('div', 'pts-form-head');
    const mid = el('div', 'mid');
    mid.append(el('div', 'pts-form-title', '从 MoviePilot 导入订阅'),
      el('div', 'pts-form-sub',
        '把 MP 里已订阅的复制成这里的任务；可以顺手删掉 MP 那条，避免两边各下一遍'));
    const btnClose = el('button', 'pts-icon-btn');
    btnClose.type = 'button';
    btnClose.append(iconEl('close', 16));
    head.append(mid, btnClose);

    const body = el('div');
    body.style.padding = '14px 18px';
    body.style.overflow = 'auto';
    body.style.flex = '0 1 auto';   // 贴着内容收紧，不要在底部留一大片空白
    const foot = el('div', 'pts-mp-foot');
    box.append(head, body, foot);

    let items = [];
    let rows = [];
    let tglRemove = null;
    let tglLib = null;

    function close() {
      document.removeEventListener('keydown', onKey);
      ov.remove();
      if (activeOverlay === ov) activeOverlay = null;
    }
    function onKey(e) { if (e.key === 'Escape') close(); }

    ov.append(box);
    ov.addEventListener('click', (e) => { if (e.target === ov) close(); });
    btnClose.addEventListener('click', close);
    document.addEventListener('keydown', onKey);
    activeOverlay = ov;
    document.body.append(ov);

    const tip = el('div', 'pts-warn tip', '正在读取 MP 订阅…');
    body.append(tip);

    function picked() {
      return rows.filter((r) => r.cb.checked && !r.cb.disabled).map((r) => r.it.id);
    }

    async function load() {
      try {
        const r = await call('GET', 'mp/subs');
        if (!r.ok) {
          tip.className = 'pts-warn';
          tip.textContent = r.message || '读取 MP 订阅失败';
          return;
        }
        items = r.items || [];
        renderList();
      } catch (e) {
        tip.className = 'pts-warn';
        tip.textContent = '读取 MP 订阅失败：' + String(e && e.message ? e.message : e);
      }
    }

    function renderList() {
      body.innerHTML = '';
      foot.innerHTML = '';
      rows = [];
      if (!items.length) {
        const empty = el('div', 'pts-warn tip');
        empty.textContent = 'MP 里没有订阅任务，不用导入';
        body.append(empty);
        return;
      }

      const bar = el('div', 'pts-bar');
      bar.style.margin = '0 0 10px';
      const selAll = button('全选可导入的', () => {
        for (const row of rows) if (!row.cb.disabled) row.cb.checked = true;
        countSel();
      }, '');
      const countEl = el('span', 'pts-muted', '');
      const refresh = button('重新读取', () => { load(); }, 'ghost');
      refresh.prepend(iconEl('refresh', 14));
      bar.append(selAll, refresh, countEl);
      body.append(bar);

      const list = el('div', 'pts-mp-list');
      for (const it of items) {
        const row = el('label', 'pts-mp-row' + (it.imported_id ? ' off' : ''));
        const cb = el('input');
        cb.type = 'checkbox';
        cb.checked = !it.imported_id;
        cb.disabled = !!it.imported_id;
        if (it.imported_id) cb.title = '插件里已经有这部（TMDB ID 相同），不用重复导入';
        const main = el('div', 'pts-mp-main');
        main.append(el('div', 'pts-mp-name', it.name || '(没有名字)'));
        const bits = [];
        if (it.year) bits.push(it.year);
        if (it.kind === 'movie') bits.push('电影');
        else if (it.season && it.season > 1) bits.push('第 ' + it.season + ' 部');
        else bits.push('剧集');
        if (it.total_episode) bits.push('共 ' + it.total_episode + ' 集');
        if (it.start_episode) bits.push('MP 从第 ' + it.start_episode + ' 集补');
        if (it.lack_episode) bits.push('还差 ' + it.lack_episode + ' 集');
        bits.push(it.state_text || '状态未知');
        main.append(el('div', 'pts-mp-meta', bits.join(' · ')));
        const line2 = [];
        line2.push((it.site_names || []).length
          ? '站点：' + it.site_names.join('、')
          : '站点：MP 里没设，导入后自己勾一下');
        const rr = [it.resolution, it.quality].filter(Boolean).join(' · ');
        if (rr) line2.push('MP 原规则 ' + rr);
        main.append(el('div', 'pts-mp-meta', line2.join('　')));
        const badge = el('span', 'pts-mp-badge' + (it.imported_id ? ' on' : ''),
          it.imported_id ? '插件里已有' : '可导入');
        row.append(cb, main, badge);
        cb.addEventListener('change', countSel);
        rows.push({ cb, it });
        list.append(row);
      }
      body.append(list);

      tglRemove = toggle('导入后删除 MP 里这条', true, null);
      tglRemove.node.title = '勾上后导入成功即从 MP 删除，避免插件和 MP 各下一遍';
      tglLib = toggle('跳过媒体库已入库的集', true, null);
      tglLib.node.title = '读媒体库，把已入库的集记进台账，导入后只补其它集';
      const btnImport = button('导入选中', () => doImport(), 'primary');
      btnImport.prepend(iconEl('importIn', 15));
      const btnDel = button('只删 MP 里的', () => doDelete(), 'danger');
      btnDel.title = '不导入，只把 MP 里勾选的订阅删掉';
      foot.append(tglRemove.node, tglLib.node, el('span', 'pts-spacer'), btnImport, btnDel);
      countSel();

      function countSel() {
        const n = picked().length;
        const dup = items.filter((it) => it.imported_id).length;
        countEl.textContent = `共 ${items.length} 条 · 已选 ${n} 条`
          + (dup ? ` · ${dup} 条插件里已有` : '');
        btnImport.disabled = n === 0;
        btnDel.disabled = n === 0;
      }
    }

    async function doImport() {
      const ids = picked();
      if (!ids.length) return;
      const btn = foot.querySelector('.pts-btn.primary');
      const old = btn ? btn.textContent : '';
      if (btn) { btn.disabled = true; btn.textContent = '导入中…'; }
      try {
        const r = await call('POST', 'mp/import', {
          ids,
          remove: tglRemove ? tglRemove.get() : true,
          with_library: tglLib ? tglLib.get() : true,
        });
        await reloadSubs();
        alert(r.message || (r.ok ? '导入完成' : '导入失败'));
        if (r.ok) { close(); switchTab('subs'); return; }
      } catch (e) {
        alert('导入失败：' + String(e && e.message ? e.message : e));
      }
      if (btn) { btn.disabled = false; btn.textContent = old; }
    }

    async function doDelete() {
      const ids = picked();
      if (!ids.length) return;
      const names = items.filter((it) => ids.indexOf(it.id) >= 0).map((it) => it.name);
      if (!confirm(`确定从 MP 删除这 ${ids.length} 条订阅？\n\n${names.slice(0, 6).join('、')}`
        + (names.length > 6 ? ' 等' : '') + '\n\n删除后 MP 不再自动追这些剧；已经下好的文件不受影响。')) {
        return;
      }
      const btn = foot.querySelector('.pts-btn.danger');
      const old = btn ? btn.textContent : '';
      if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
      try {
        const r = await call('POST', 'mp/delete', { ids });
        alert(r.message || (r.ok ? '已删除' : '删除失败'));
        const bad = r.failed || [];
        items = items.filter((it) => ids.indexOf(it.id) < 0 || bad.indexOf(it.id) >= 0);
        renderList();
      } catch (e) {
        alert('删除失败：' + String(e && e.message ? e.message : e));
        if (btn) { btn.disabled = false; btn.textContent = old; }
      }
    }

    await load();
  }

  // -------------------------------------------------------------- 订阅列表
  function renderSubs() {
    closeLibPop();
    const p = panels.subs;
    p.innerHTML = '';
    if (!state.options) {
      p.append(el('div', 'pts-muted', '加载中…'));
      return;
    }

    const probe = state.probe || {};
    if (state.options.ok === false) {
      banner(p, '读取 MoviePilot 配置失败：' + (state.options.message || '未知原因')
        + '。请检查 MP 是否完成用户认证、站点是否已启用。', 'bad');
    } else if (probe.ok === false || probe.site_error || probe.downloader_error) {
      banner(p, '读取 MoviePilot 配置失败：' + (probe.site_error || probe.downloader_error || '未知原因')
        + '。请检查 MP 是否完成用户认证、站点是否已启用。', 'bad');
    } else if (probe.searchable_count === 0) {
      banner(p, 'MoviePilot 当前没有可用的搜索索引（多见于 MP 未完成用户认证或站点未启用）。'
        + '订阅会照常按计划执行，但可能搜不到资源，请先在 MP 里确认站点可用。');
    }

    if (!state.subs.length) {
      const empty = el('div', 'pts-empty');
      const ico = el('div', 'pts-empty-ico');
      ico.append(iconEl('film', 28));
      empty.append(ico, el('h3', '', '还没有订阅任务'),
        el('p', '', '创建任务后可以为每个订阅分别设置站点、资源规则、下载容器和执行时间，'
          + '到点自动去勾选站点寻找资源。'));
      const emptyBar = el('div', 'pts-bar');
      emptyBar.style.justifyContent = 'center';
      emptyBar.style.marginTop = '10px';
      const createFirst = button('创建第一个任务', () => openForm(null), 'primary');
      createFirst.prepend(iconEl('plus', 15));
      // MP 里已有订阅时，直接搬过来最省事
      const importFirst = button('从 MP 导入已有订阅', () => openMpImport(), '');
      importFirst.prepend(iconEl('importIn', 15));
      importFirst.title = '读取 MoviePilot 自带的订阅，一键复制成插件任务，并可同时删除 MP 里那条';
      emptyBar.append(createFirst, importFirst);
      empty.append(emptyBar);
      p.append(empty);
      return;
    }

    // 分区：订阅中 / 已完结。已完结是归档记录，不再补搜，也不和订阅中混在一起。
    const activeList = state.subs.filter((s) => !s.archived);
    const doneList = state.subs.filter((s) => s.archived);

    const bar = el('div', 'pts-bar');
    // 分区切换放在最左边（「新建任务」之前），一眼就能在两种列表间切
    const seg = el('div', 'pts-seg');
    const segBtn = (key, label, n) => {
      const b = el('button', key === state.viewTab ? 'active' : '');
      b.type = 'button';
      b.title = key === 'done'
        ? '已全部下完的订阅：只作记录，不会再自动补搜，删了文件也不会重下'
        : '还在补的订阅：按计划到点去站点搜';
      b.append(el('span', '', label), el('span', 'n', String(n)));
      b.addEventListener('click', () => {
        if (state.viewTab === key) return;
        state.viewTab = key;
        renderSubs();
      });
      return b;
    };
    seg.append(segBtn('active', '订阅中', activeList.length),
               segBtn('done', '已完结', doneList.length));
    const add = button('新建任务', () => openForm(null), 'primary');
    add.prepend(iconEl('plus', 15));
    const syncMeta = button('同步海报', async () => {
      syncMeta.disabled = true;
      const old = syncMeta.textContent;
      syncMeta.textContent = '查询中…';
      try {
        const r = await call('POST', 'meta/refresh', { force: false });
        await reloadSubs();
        if (r.message) alert(r.message);
      } catch (e) {
        alert('同步失败：' + String(e && e.message ? e.message : e));
      } finally {
        syncMeta.disabled = false;
        syncMeta.textContent = old;
      }
    }, '');
    syncMeta.title = '按剧名到 TMDB 查海报、年份和总集数；已有海报的会跳过，同时刷新一次媒体库入库状态';
    // 从 MP 导入：MP 里已订阅的复制过来（可顺手删掉 MP 那条），省得两边各填一遍
    const importMp = button('从 MP 导入', () => openMpImport(), '');
    importMp.prepend(iconEl('importIn', 15));
    importMp.title = '读取 MoviePilot 自带的订阅，一键复制成插件任务，并可同时删除 MP 里那条';
    // 「找资源」不放这里了：它在左侧导航栏有独立入口（#/plugin-app/PtSubscriber/search），
    // 页面里再放一个按钮就是两个一样的入口
    // 统计信息独立成行，放在工具栏上方右侧，避免与按钮挤在一起
    const status = el('div', 'pts-status');
    const statusEl = el('span', 'pts-muted',
      `${activeList.length} 个订阅中 · ${doneList.length} 个已完结`
      + ` · 站点 ${probe.site_count ?? (state.options.sites || []).length} 个`
      + ` · 下载器 ${(state.options.downloaders || []).length} 个`
      + ` · 调度器${probe.scheduler_running ? '运行中' : '未运行'}`);
    status.append(statusEl);
    p.append(status);

    bar.append(seg, add, importMp, syncMeta);
    p.append(bar);

    const list = state.viewTab === 'done' ? doneList : activeList;
    if (!list.length) {
      // 分区为空：给一句能看懂的说明，不硬撑一张空网格
      const empty = el('div', 'pts-empty');
      const ico = el('div', 'pts-empty-ico');
      ico.append(iconEl(state.viewTab === 'done' ? 'save' : 'film', 28));
      if (state.viewTab === 'done') {
        empty.append(ico, el('h3', '', '还没有已完结的订阅'),
          el('p', '', '订阅的集数全部下完、TMDB 上也播完之后，会自动挪到这里归档。'
            + '归档的订阅不再补搜，看完把文件删了也不会重新下载。'));
      } else {
        empty.append(ico, el('h3', '', '订阅中都清完了'),
          el('p', '', '当前没有还在补的订阅，去「已完结」看看之前下完的，或新建一个任务。'));
      }
      const emptyBar = el('div', 'pts-bar');
      emptyBar.style.justifyContent = 'center';
      emptyBar.style.marginTop = '10px';
      const goBtn = button(state.viewTab === 'done' ? '看订阅中' : '看已完结',
        () => { state.viewTab = state.viewTab === 'done' ? 'active' : 'done'; renderSubs(); }, '');
      const newBtn = button('新建任务', () => openForm(null), 'primary');
      newBtn.prepend(iconEl('plus', 15));
      emptyBar.append(goBtn, newBtn);
      empty.append(emptyBar);
      p.append(empty);
      return;
    }

    const grid = el('div', 'pts-tasks');
    for (const sub of list) grid.append(taskCard(sub));
    p.append(grid);
  }

  function posterFallback(sub) {
    const box = el('div', 'pts-poster ph', String(sub.name || '?').trim().slice(0, 1));
    return box;
  }

  function posterNode(sub) {
    if (!sub.poster_url) return posterFallback(sub);
    const img = el('img', 'pts-poster');
    img.src = sub.poster_url;
    img.alt = '';
    img.loading = 'lazy';
    img.referrerPolicy = 'no-referrer';
    // 图片被墙/失效时不至于半边空白，退回首字占位
    img.addEventListener('error', () => img.replaceWith(posterFallback(sub)));
    return img;
  }

  function ago(text) {
    const raw = String(text || '').trim();
    if (!raw) return '未执行';
    const t = Date.parse(raw.replace(' ', 'T'));
    if (!isFinite(t)) return raw.slice(5, 16);
    const diff = Math.max(0, Date.now() - t) / 1000;
    if (diff < 90) return '刚刚';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + ' 天前';
    return raw.slice(0, 10);
  }

  // 「下次更新」直接写日期+时间：11/28 19:00；跨年才补年份 2027/01/05 19:00。
  // 以前写「今天 19:00」，隔几天再看根本不知道是哪天，得靠悬停。
  function nextLabel(text) {
    const raw = String(text || '').trim();
    if (!raw) return '';
    const t = Date.parse(raw.replace(' ', 'T'));
    if (!isFinite(t)) return raw.slice(5, 16);
    const d = new Date(t);
    const pad = (n) => String(n).padStart(2, '0');
    const md = pad(d.getMonth() + 1) + '/' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    return d.getFullYear() === new Date().getFullYear() ? md : d.getFullYear() + '/' + md;
  }
  const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

  // 「下一集播出日期」压成短文案：11/28 19:00（播出日 + 订阅的下载时间点）。
  // air_next_date 形如 "2026-11-28"（纯日期），timeStr 形如 "19:00"。
  function airLabel(dateStr, timeStr) {
    const raw = String(dateStr || '').trim().slice(0, 10);
    if (!raw) return '';
    const t = Date.parse(raw + 'T00:00:00');
    if (!isFinite(t)) return raw;
    const d = new Date(t);
    const pad = (n) => String(n).padStart(2, '0');
    const hm = String(timeStr || '19:00').trim() || '19:00';
    const md = pad(d.getMonth() + 1) + '/' + pad(d.getDate()) + ' ' + hm;
    return d.getFullYear() === new Date().getFullYear() ? md : d.getFullYear() + '/' + md;
  }

  async function runSub(sub) {
    try {
      const r = await call('POST', 'sub/run', { id: sub.id });
      await reloadAll();
      // 后台执行刚启动，本轮结果还没产生；r.last 是全局最新日志，
      // 用了就会弹成别的订阅的记录（串台），这里只用本次回执 message。
      alert(r.ok
        ? (r.message || '已在后台执行一轮，结果按订阅通知发送')
        : '执行失败：' + (r.message || '未知错误'));
    } catch (e) {
      alert('执行失败：' + String(e && e.message ? e.message : e));
    }
  }

  async function toggleSub(sub) {
    await call('POST', 'sub/toggle', { id: sub.id, enabled: !sub.enabled });
    await reloadSubs();
  }

  async function archiveSub(sub, archived) {
    if (archived) {
      const ok = confirm('把「' + sub.name + '」标为已完结？\n\n'
        + '它会挪到「已完结」分区，不再自动补搜；'
        + '看完把文件删了也不会重新下载。之后可以随时恢复。');
      if (!ok) return;
    }
    const r = await call('POST', 'sub/archive', { id: sub.id, archived: !!archived });
    if (!r.ok) { alert(r.message || '操作失败'); return; }
    // 恢复后跳回「订阅中」，免得用户以为没生效
    if (!archived) state.viewTab = 'active';
    await reloadSubs();
  }

  async function resetSub(sub) {
    if (!confirm('清空「' + sub.name + '」的补搜进度？\n\n'
      + '会一并清掉它的已下载资源记录和运行记录，之后从起始集重新补。')) return;
    try {
      const r = await call('POST', 'sub/reset', { id: sub.id });
      if (!r.ok) { alert(r.message || '操作失败'); return; }
      await reloadSubs();
      // v1.10.93：清空进度是「真清空」——已下载资源 + 运行记录一并清掉，
      // 并抑制媒体库旧集并回，避免目标立刻跳回旧进度。明确提示用户。
      alert(r.message || '已清空补搜进度，之后从起始集重新补');
    } catch (e) {
      alert('清空失败：' + String(e && e.message ? e.message : e));
    }
  }

  async function deleteSub(sub) {
    if (!confirm('确定删除订阅「' + sub.name + '」？')) return;
    await call('POST', 'sub/delete', { id: sub.id });
    await reloadSubs();
  }

  function kebabMenu(sub, card) {
    const btn = el('button', 'pts-kebab');
    btn.type = 'button';
    btn.title = '更多操作';
    btn.innerHTML = '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor">'
      + '<circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/>'
      + '<circle cx="12" cy="19" r="1.8"/></svg>';
    let menu = null;
    const close = () => { if (menu) { menu.remove(); menu = null; } };
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (menu) { close(); return; }
      menu = el('div', 'pts-menu');
      const item = (label, icon, fn, cls) => {
        const b = el('button', cls || '');
        b.type = 'button';
        b.append(iconEl(icon, 14), el('span', '', label));
        b.addEventListener('click', async (e) => {
          e.stopPropagation();
          close();
          await fn();
        });
        menu.append(b);
      };
      if (sub.archived) {
        // 已完结归档：不给「立即执行」——它本来就不会再跑，要跑先恢复
        item('恢复到订阅中', 'refresh', () => archiveSub(sub, false));
        item('编辑任务', 'edit', () => openForm(sub));
        item('删除任务', 'trash', () => deleteSub(sub), 'danger');
      } else {
        item('立即执行', 'play', () => runSub(sub));
        item('编辑任务', 'edit', () => openForm(sub));
        if (sub.kind !== 'movie') item('清空进度', 'rewind', () => resetSub(sub));
        item(sub.enabled ? '停用任务' : '启用任务', 'refresh', () => toggleSub(sub));
        // 手动提前归档：不想再补了、但想留条记录时用
        item('标为已完结', 'save', () => archiveSub(sub, true));
        item('删除任务', 'trash', () => deleteSub(sub), 'danger');
      }
      card.append(menu);
      setTimeout(() => {
        const away = (e) => {
          if (menu && !menu.contains(e.target) && e.target !== btn) {
            close();
            document.removeEventListener('click', away);
          }
        };
        document.addEventListener('click', away);
      }, 30);
    });
    return btn;
  }

  // 媒体库集数标签：卡片第二行右侧的「已入库 X 集」。
  // 悬停立即展开具体是哪几集；点击可钉住，方便移开鼠标慢慢看；再点或点别处收起。
  // 浮层是挂在 body 上的单例（fixed 定位），不遮本卡文字、也不被卡片 overflow 裁掉。
  // 老订阅还没同步过媒体库时 library_eps 是「下到过的集」的回退值，标题里写清楚。
  let libPop = null, libPopTag = null, libPinned = false, libDocOff = null;
  function ensureLibPop() {
    if (libPop && libPop.parentNode) return libPop;
    libPop = el('div', 'pts-libpop' + (root.classList.contains('pts-dark') ? ' pts-dark' : ''));
    libPop.append(el('div', 'pts-libpop-head'), el('div', 'pts-libpop-list'), el('div', 'pts-libpop-foot'));
    document.body.appendChild(libPop);
    window.addEventListener('scroll', placeLibPop, true);
    window.addEventListener('resize', placeLibPop);
    return libPop;
  }
  function placeLibPop() {
    if (!libPop || !libPopTag || !libPop.classList.contains('show')) return;
    const tr = libPopTag.getBoundingClientRect();
    const pr = libPop.getBoundingClientRect();
    let left = tr.right - pr.width;                        // 右对齐标签
    left = Math.max(8, Math.min(left, window.innerWidth - pr.width - 8));
    let top = tr.bottom + 8;                               // 默认落在标签下方
    if (top + pr.height > window.innerHeight - 8) top = tr.top - pr.height - 8; // 下方放不下就翻到上方
    top = Math.max(8, top);
    libPop.style.left = Math.round(left) + 'px';
    libPop.style.top = Math.round(top) + 'px';
  }
  function openLibPop(tag, eps, n) {
    ensureLibPop();
    libPopTag = tag;
    const nums = epNums(eps);
    const gap = epGapText(nums);
    libPop.children[0].textContent = '已入库集数（按集号升序）';
    libPop.children[1].textContent = epSeqText(nums);
    libPop.children[2].textContent = '共 ' + (nums.length || n) + ' 集' + (gap ? ' · ' + gap : '');
    libPop.classList.add('show');
    placeLibPop();
  }
  function closeLibPop() {
    if (libPop) libPop.classList.remove('show');
    libPinned = false;
    libPopTag = null;
    if (libDocOff) { document.removeEventListener('click', libDocOff); libDocOff = null; }
  }
  function libTag(sub) {
    // 电影没有集数可数，只看媒体库里有没有这部
    if (sub.kind === 'movie') {
      if (!sub.lib_in) return null;
      const mtag = el('span', 'pts-libtag', '已入库');
      mtag.title = '媒体库里已经有这部电影了';
      return mtag;
    }
    const eps = Array.isArray(sub.library_eps)
      ? sub.library_eps.slice().sort((a, b) => a - b) : [];
    const n = Number(sub.lib_count) || eps.length || 0;
    if (!n) return null;
    const tag = el('span', 'pts-libtag', '已入库 ' + n + ' 集');
    if (!eps.length) {
      tag.title = '媒体库已入库 ' + n + ' 集';
      return tag;
    }
    tag.addEventListener('mouseenter', () => { if (!libPinned || libPopTag === tag) openLibPop(tag, eps, n); });
    tag.addEventListener('mouseleave', () => { if (!libPinned) closeLibPop(); });
    tag.addEventListener('click', (e) => {
      e.stopPropagation();
      if (libPinned && libPopTag === tag) { closeLibPop(); return; }
      libPinned = true;
      openLibPop(tag, eps, n);
      if (!libDocOff) {
        libDocOff = () => closeLibPop();
        document.addEventListener('click', libDocOff);
      }
    });
    return tag;
  }

  function taskCard(sub) {
    const card = el('div', 'pts-pcard' + (sub.enabled ? '' : ' off') + (sub.poster_url ? '' : ' noposter'));

    // 海报当主角：顶部通栏大图，标题压在图片底部
    const wrap = el('div', 'pts-pwrap');
    wrap.append(posterNode(sub), el('div', 'pts-veil'));

    const top = el('div', 'pts-ptop');
    top.append(el('div', 'pts-pname', sub.name));
    const meta = el('div', 'pts-pmeta');
    if (sub.year) meta.append(el('span', 'pts-year', sub.year));
    if (sub.kind === 'movie') meta.append(el('span', 'pts-sbadge', '电影'));
    else if (sub.season) meta.append(el('span', 'pts-sbadge', 'S' + String(sub.season).padStart(2, '0')));
    // 日期不再挂在海报上（「11/21 更」容易和「11 集 / 21 集」看混），
    // 改成区间徽标；整季已经播完的补一个「已完结」，让人知道为什么一直没新集。
    if (sub.kind !== 'movie' && sub.scope_total) {
      const scStart = Number(sub.scope_start || 1);
      const scEnd = Number(sub.scope_end || sub.total_eps || 0);
      const range = el('span', 'pts-sbadge', `第 ${scStart}~${scEnd} 集`);
      range.title = `订阅第 ${scStart}~${scEnd} 集，共 ${sub.scope_total} 集`;
      meta.append(range);
    }
    if (sub.archived) {
      // 已归档：徽标换成实心的「已完结」，和「TMDB 播完但还在补」区分开
      const fin = el('span', 'pts-sbadge done', '已完结');
      fin.title = '订阅已全部下完并归档：只作记录，不再自动补搜，删了文件也不会重下';
      meta.append(fin);
    } else if (sub.air_state === 'finished') {
      const fin = el('span', 'pts-sbadge', '已完结');
      fin.title = 'TMDB 上这一季已经播完，插件只补还没下到的集';
      meta.append(fin);
    }
    if (!sub.enabled) meta.append(el('span', 'pts-sbadge off', '已停用'));
    if (meta.childNodes.length) top.append(meta);
    wrap.append(top);

  // 海报右上角只留「更多操作」（kebab）；「找资源」挪到顶部工具条，
  // 和「同步海报」并排——用户的要求是别缩在卡片角上
  const kebab = kebabMenu(sub, card);
    kebab.classList.add('on-poster');
    wrap.append(kebab);
    card.append(wrap);

    const bodyEl = el('div', 'pts-pbody');
    const prog = el('span', 'pts-prog');
    prog.append(iconEl('download', 13));
    const done = Number(sub.done_eps || 0);
    const total = Number(sub.total_eps || 0);
    // 卡片只说三件事：订阅了第几集到第几集、已经下了多少集、还差多少集。
    // 不再用「3/36」和「11/21 更」这种斜杠写法——日期和分数长得一样，看的人会混。
    const scTotal = Number(sub.scope_total || 0);
    const scDone = Number(sub.scope_done || 0);
    const scLeft = Number(sub.scope_left || 0);
    const scStart = Number(sub.scope_start || 0) || 1;
    const scEnd = Number(sub.scope_end || 0) || total;
    const lib = Number(sub.lib_count || 0) || (sub.library_eps ? sub.library_eps.length : 0);
    const high = Number(sub.high_ep || 0);
    // 「已下 12 集」看不出下到第几集了：有人从第 10 集才开始订阅，12 集可能已到 21 集。
    // 主数字改成集号口径「下到第 21 集」，集数总量放到第二行小字，两边互补不打架。
    const scHigh = Number(sub.scope_high || 0) || Math.min(high || 0, scEnd || high || 0);
    if (sub.kind === 'movie') {
      // 电影只有三种状态：下好了（入库）、正在下载、还没开始。
      // 不再写「待补 1 集」——电影就一集，没有「下次」也没有进度条。
      const mtext = sub.lib_in ? '已完成'
        : (sub.dl_state === 'downloading' ? '下载中' : '待下载');
      prog.append(el('b', '', mtext));
    } else if (scHigh) {
      // 「下到 21 集」而不是「下到第 21 集」：430px 手机两列时卡片内容只有 ~170px，
      // 多一个「第」字就会被挤成「下到第 21 / 集」两行，完整说法放悬停提示里
      prog.append(el('b', '', '下到 ' + scHigh + ' 集'));
    } else if (lib) {
      prog.append(el('b', '', '库有 ' + lib + ' 集'));
    } else {
      prog.append(el('b', '', '待补搜'));
    }
    // 主数字的完整口径放悬停：卡片上为了窄屏只写「下到 21 集」
    prog.title = sub.kind === 'movie'
      ? (sub.lib_in ? '这部电影已经在媒体库里了' : '电影：下到即止')
      : (scHigh ? `已下到第 ${scHigh} 集（订阅第 ${scStart}~${scEnd} 集，区间内已下 ${scDone} 集，共 ${scTotal} 集）`
                : (lib ? `媒体库现有 ${lib} 集，还没开始补搜` : '还没下到任何一集，到点自动去站点搜'));
    bodyEl.append(prog, el('span', 'sp'));
    // 右下角：整部已经下完的写「已完成」，不再给一个不会再发生的「下次更新」；
    // 其余显示下次更新的具体日期时间（11/28 19:00），没有下次的回退到上次执行 / 待首跑。
    // 「下完了没有」不能只看本地台账：台账只说我们下过哪几集，说不了这剧还更不更新。
    // 用户的原话是「TMDB 说完成了才是完成了」——TMDB 还挂着下一集（且落在订阅区间里），
    // 就还没完，右下角继续显示那一集的播出日；只有 TMDB 这一季播完了才写「已完成」。
    const scopeFull = scTotal > 0 ? scDone >= scTotal : (total > 0 && done >= total);
    const nextEp = Number(sub.air_next_ep || 0);
    const nextInScope = nextEp > 0 && nextEp >= (scStart || 1) && (!scEnd || nextEp <= scEnd);
    const tmdbPending = sub.air_done !== true && nextInScope;
    const allDone = sub.kind === 'movie' ? !!sub.lib_in : (scopeFull && !tmdbPending);
    let whenText = '';
    let whenTitle = '';
    if (sub.archived) {
      // 已归档：右下角固定写「已完结」，不再显示任何「下次更新」——它不会再跑
      whenText = '已完结';
      whenTitle = '已归档：不会再去站点补搜，看完把文件删了也不会重新下载。'
        + '要重新补，点右上角「⋯」→「恢复到订阅中」（归档时间 '
        + (sub.archived_at ? String(sub.archived_at).slice(0, 10) : '—') + '）';
    } else if (allDone) {
      whenText = '已完成';
      whenTitle = sub.kind === 'movie'
        ? '这部电影已经在媒体库里了，不会再下载'
        : `订阅的第 ${scStart}~${scEnd} 集已全部下完（${scDone}/${scTotal}），TMDB 这一季也没有新集了，不会再补`;
    } else if (sub.dl_state === 'downloading') {
      // 已经提交、还在下载 / 等整理入库：这一行写「下载中」比「待补 3 集」有用得多，
      // 一眼看得出「系统真的动了」，不用去翻运行记录。
      whenText = '下载中';
      whenTitle = (sub.kind === 'movie'
        ? '电影已提交下载，正在下载 / 等待整理入库；入库后自动进入「已完结」'
        : '已提交下载，正在下载 / 等待整理入库；这一集进媒体库后就变成「已完成」')
        + (sub.next_run_at ? `（下次检查 ${sub.next_run_at}）` : '');
    } else if (sub.air_next_date && !sub.air_done && (nextInScope || !nextEp)) {
      // 优先显示「下一集真正播出的日期」：这是下次需要下载的日子。
      // 订阅区间已到最后一集但还没下完时（区间 > 实际集数），air_next_date
      // 可能是最后一集的播出日，仍能提示「该等这集」。
      whenText = airLabel(sub.air_next_date, sub.schedule_time);
      const at = Date.parse(String(sub.air_next_date).slice(0, 10) + 'T00:00:00');
      whenTitle = '下一集' + (sub.air_next_ep ? ' 第' + sub.air_next_ep + '集' : '')
        + ' 将于 ' + sub.air_next_date + ' 播出，'
        + '到点去站点搜' + (sub.schedule_time ? '（' + sub.schedule_time + '）' : '')
        + (isFinite(at) ? '，' + WEEK[new Date(at).getDay()] : '')
        + (scopeFull ? '；订阅区间已经下完，这是 TMDB 后续还在更的集' : '');
    } else if (scLeft > 0) {
      // TMDB 这一季已经播完（或查不到播出表），但订阅区间还差几集：
      // 别再写「已完成」，也别显示一个已经过去的日子，直接说还差几集。
      whenText = '待补 ' + scLeft + ' 集';
      whenTitle = `订阅第 ${scStart}~${scEnd} 集里还有 ${scLeft} 集没下到，`
        + (sub.air_done ? 'TMDB 这一季已播完，' : '')
        + '到点会自动再去站点补搜'
        + (sub.next_run_at ? `（下次 ${sub.next_run_at}）` : '');
    } else if (sub.next_run_at && sub.kind !== 'movie') {
      whenText = nextLabel(sub.next_run_at);
      const t = Date.parse(String(sub.next_run_at).replace(' ', 'T'));
      whenTitle = '下次更新 ' + sub.next_run_at
        + (isFinite(t) ? '（' + WEEK[new Date(t).getDay()] + '）' : '');
    } else if (sub.kind === 'movie') {
      // 电影没提交过：不谈「下次更新」，只说还没下
      whenText = sub.enabled ? '待下载' : '已停用';
      whenTitle = sub.enabled
        ? '还没提交下载：点「立即执行」马上搜一轮，或到点自动去站点搜'
        : '订阅已停用';
    } else if (sub.last_run_at) {
      whenText = ago(sub.last_run_at);
      whenTitle = '上次执行 ' + sub.last_run_at;
    } else {
      whenText = sub.enabled ? '待首跑' : '已停用';
      whenTitle = sub.enabled ? '还没执行过，保存后按计划自动跑' : '订阅已停用';
    }
    if (sub.last_run_at && (sub.next_run_at || sub.air_next_date) && !allDone) {
      whenTitle += '；上次 ' + sub.last_run_at + (sub.last_status === 'ok' ? '（成功）' : '');
    }
    const when = el('span', (allDone || sub.archived) ? 'pts-wdone' : '', whenText);
    when.title = whenTitle;
    bodyEl.append(when);
    card.append(bodyEl);

    // 第二行小字：订阅区间 + 一共几集 + 还差几集（+ 媒体库已入库几集）。
    // 用户说过「外面的数字要和里面填的对得上」，所以区间直接摊开写，不缩成 3/36。
    if (sub.kind === 'movie') {
      // 电影只有「入了没入」两种状态：主数字已经写了「已入库」，这行只补一句说明，别重复
      bodyEl.style.paddingBottom = '3px';
      const info = el('div', 'pts-psub');
      if (sub.lib_in) {
        info.append(el('span', 'pts-libtag', '媒体库已入库'));
        info.title = '媒体库里（或转移记录里）已经有这部电影了，不用再下';
      } else if (sub.dl_state === 'downloading') {
        info.append(el('span', '', '下载器已收 · 等待转移入库'));
        info.title = '下载器已经收下这部电影，等 MP 刮削转移进媒体库；入库后自动移入「已完结」';
      } else {
        info.append(el('span', '', '还没下载'));
        info.title = '还没搜到或还没提交，点「立即执行」马上搜一轮，或到点自动去站点找';
      }
      card.append(info);
    } else if (scTotal) {
      bodyEl.style.paddingBottom = '3px';
      const info = el('div', 'pts-psub');
      const left = `订阅第 ${scStart}~${scEnd} 集 · 共 ${scTotal} 集`
        + (sub.archived ? ' · 已归档' : (scLeft ? ` · 缺 ${scLeft} 集` : ''));
      info.append(el('span', '', left));
      const libEl = libTag(sub);
      if (libEl) info.append(el('span', 'sp'), libEl);
      info.title = `订阅第 ${scStart}~${scEnd} 集，共 ${scTotal} 集；`
        + (scHigh ? `已下到第 ${scHigh} 集（区间内已下 ${scDone} 集）` : `已下 ${scDone} 集`)
        + `，还差 ${scLeft} 集。`
        + '已下过的集（包括看完删掉的）不会重复下载；右侧「已入库」悬停可看具体集数。';
      card.append(info);
    }

    // 底部细进度条：同样按区间画，填满就代表这个任务下完了
    if (sub.kind !== 'movie' && scTotal > 0) {
      const bar = el('div', 'pts-pbar');
      const fill = el('span');
      fill.style.width = Math.min(100, Math.round((scDone / scTotal) * 100)) + '%';
      bar.append(fill);
      card.append(bar);
    }
    card.addEventListener('click', () => openForm(sub));
    return card;
  }

  // -------------------------------------------------------------- 订阅表单
  function openForm(sub) {
    if (activeOverlay) activeOverlay.remove();
    const ov = el('div', 'pts-ov' + (root.classList.contains('pts-dark') ? ' pts-dark' : ''));
    const form = el('div', 'pts-form');

    const headEl = el('div', 'pts-form-head');
    const mid = el('div', 'mid');
    mid.append(el('div', 'pts-form-title', sub ? '编辑订阅任务' : '新建订阅任务'),
      el('div', 'pts-form-sub', '站点与下载器直接取自 MoviePilot，这里只需勾选'));
    const btnSave = button('', null, 'primary');
    btnSave.append(iconEl('save', 15), el('span', '', '保存任务'));
    const btnRun = button('', null, '');
    btnRun.title = '保存后立即按规则搜一轮，不用等到计划时间';
    btnRun.append(iconEl('play', 15), el('span', '', '保存并执行'));
    const btnClose = el('button', 'pts-icon-btn');
    btnClose.type = 'button';
    btnClose.append(iconEl('close', 16));
    headEl.append(mid, btnRun, btnSave, btnClose);
    form.append(headEl);

    const body = el('div', 'pts-form-body');
    const mainCol = el('div', 'pts-form-main');
    const aside = el('div', 'pts-summary');
    body.append(mainCol, aside);

    const err = el('div', 'pts-err');
    mainCol.append(err);

    const opts = state.options.rule_options || {};
    // 新建订阅（sub 为空）时套用「运行记录 → 固定设置」里的默认站点与规则
    const subDefaults = state.options.defaults || {};
    const rules = (sub && sub.rules) || subDefaults.rules || {};

    // ① 订阅填写：只留名称、第几部、集数区间（剧集/电影由是否填集数自动判断）
    const sec1 = el('div', 'pts-sec');
    const h1 = el('div', 'pts-sec-h');
    h1.append(el('h4', '', '订阅填写'), el('span', 'pts-req', '必填'));
    sec1.append(h1, el('div', 'pts-sec-desc',
      '订阅名称就是站点搜索关键词，填剧名即可；类型选剧集会自动到 TMDB 取海报和总集数。填了集数就一集一集补，不填就一次收下命中的资源'));
    const segKind = segmented([{ value: 'series', label: '剧集' }, { value: 'movie', label: '电影' }],
      (sub && sub.kind) || 'series', () => { applyKind(); sync(); metaPicker.reload(); });
    const kindRow = el('div', 'pts-f');
    kindRow.style.marginBottom = '12px';
    kindRow.append(el('span', '', '类型'), segKind.node);
    sec1.append(kindRow);

    const g1 = el('div', 'pts-grid2');
    const fName = textInput(sub ? sub.name : '', 'text', '例如：庆余年');
    const fSeason = textInput(sub && sub.season ? sub.season : '', 'number', '不分部留空');
    const seasonField = field('第几部（季）', fSeason);
    g1.append(field('订阅名称', fName), seasonField);
    const fEpStart = textInput(sub && sub.ep_start ? sub.ep_start : '', 'number', '例如 1');
    const fEpEnd = textInput(sub && sub.ep_end ? sub.ep_end : '', 'number', '例如 40');
    const g1b = el('div', 'pts-grid2');
    g1b.style.marginTop = '12px';
    g1b.append(field('订阅集数 · 从', fEpStart), field('到', fEpEnd));
    // ---- 推荐更新日：默认取 TMDB 下一集播出日期（真实时间），用户可自己改 ----
    const fRecommend = textInput(sub ? sub.recommend_date : '', 'date');
    const recommendWrap = field('推荐更新日', fRecommend,
      'TMDB 下一集播出日期，可改；到点提醒你补这集');
    recommendWrap.style.marginTop = '12px';
    // ⑥ 日期校验提示：选得比 TMDB 真实播出日还晚时报警（错过免费种子最常见的原因）
    const recWarn = el('div', 'pts-warn');
    recWarn.style.display = 'none';
    // 上次自动填的值：用户手改过就不覆盖，避免抢输入
    let autoEnd = null;         // 自动填进「到」的总集数
    let autoRecommend = '';     // 自动填进推荐日的日期
    let advance = { next_ep: null, next_air_date: '', library_eps: [] };  // /meta/advance 结果
    // ---- TMDB 候选：填名字实时查，同名作品让用户点选，避免认错 ----
    const metaPicker = createMetaPicker({
      request: call,
      input: fName,
      kind: () => segKind.get(),
      initial: sub && sub.tmdb_id ? {
        tmdb_id: sub.tmdb_id, meta_title: sub.meta_title || sub.name, year: sub.year || '',
        kind: sub.kind || 'series', total_eps: sub.total_eps || 0,
        season_count: (sub.seasons || []).length, poster_url: sub.poster_url || '',
        genres: sub.genres || [], is_anim: sub.is_anim,
      } : null,
      onPick: (m, auto) => {
        // 用户点选的条目如果换成了电影/剧集，表单跟着切
        if (!auto && m && m.kind && m.kind !== segKind.get()) {
          segKind.set(m.kind);
          applyKind();
        }
        // ① 自动读取总集数：TMDB 给了就填到「到」（用户没手填过才覆盖，避免抢输入）
        if (m && m.total_eps > 0) {
          const cur = numOrNull(fEpEnd);
          if (!cur || cur === autoEnd) {
            fEpEnd.value = m.total_eps;
            autoEnd = m.total_eps;
          }
        } else if (m) {
          autoEnd = null;
        }
        // ② 读 TMDB 下一集播出日期（推荐时间）+ 媒体库已入库集数（补全用）
        loadAdvance(m);
        sync();
      },
    });
    // 选中 TMDB 作品后：一次拿「推荐哪天更新」+「媒体库已入库哪几集」
    async function loadAdvance(m) {
      advance = { next_ep: null, next_air_date: '', library_eps: [] };
      if (!m || !m.tmdb_id || m.kind === 'movie') { sync(); return; }
      try {
        const season = numOrNull(fSeason);
        const r = await call('GET', 'meta/advance?tmdb_id=' + encodeURIComponent(m.tmdb_id)
          + (season ? '&season=' + season : ''));
        if (r && r.ok) advance = r;
      } catch (e) { /* 拿不到就保持空，不影响订阅 */ }
      if (advance.next_air_date) {
        const cur = fRecommend.value;
        if (!cur || cur === autoRecommend) {
          fRecommend.value = advance.next_air_date;
          autoRecommend = advance.next_air_date;
        }
      }
      renderEpSchedule();
      sync();
    }
    // ① 每集更新时间表：TMDB 给了整季播出表就列出来，第几集＝哪天一眼对上
    //    （用户原话：别只给一个日期，谁知道那日期是第几集？把每集对应的时间摊开看）
    const epFold = document.createElement('details');
    epFold.className = 'pts-fold pts-epfold';
    epFold.style.marginTop = '8px';
    epFold.style.display = 'none';
    const epSum = document.createElement('summary');
    epSum.className = 'pts-sec-h';
    epSum.append(el('h4', '', '每集更新时间'),
      el('span', 'pts-muted', 'TMDB 播出表 · 点开看第几集哪天播'));
    epFold.append(epSum);
    const epBody = el('div', 'pts-fold-body');
    epFold.append(epBody);
    // 按「我订阅的集数区间」算播出状态（与后端 air_scope_state 同口径）：
    // 完结规格变通 / 「已全部播完」只看订阅的这几集播完没有，
    // 不能拿整季或整季包的完结状态顶替（用户 2026-12-21 规则）。
    function scopeAirInfo() {
      const all = (advance && advance.eps) || [];
      const from = numOrNull(fEpStart) || 0;
      const to = numOrNull(fEpEnd) || 0;
      const d = new Date();
      const pad = (n) => String(n).padStart(2, '0');
      const today = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
      const whole = {
        next_ep: advance && advance.next_ep,
        next_air_date: (advance && advance.next_air_date) || '',
        done: !!(advance && advance.last_air_date && !advance.next_ep),
      };
      if (!all.length) return whole;
      const inScope = all.filter((x) => (!from || x.ep >= from) && (!to || x.ep <= to));
      if (!inScope.length) return whole;
      const future = inScope
        .filter((x) => String(x.air_date || '').slice(0, 10) > today)
        .sort((a, b) => (String(a.air_date).slice(0, 10) < String(b.air_date).slice(0, 10) ? -1 : 1));
      if (future.length) {
        return {
          next_ep: future[0].ep,
          next_air_date: String(future[0].air_date).slice(0, 10),
          done: false,
        };
      }
      // 订阅填了结束集、但 TMDB 播出表还没排到那一集（如订阅到 338、只排到 290）：
      // 区间后面还有没播/没公布的集，不能当「我订阅的这部分已播完」，保守不变通。
      if (to && all.length) {
        const knownMax = all.reduce((mx, x) => (x.ep > mx ? x.ep : mx), 0);
        if (knownMax < to) return { next_ep: null, next_air_date: '', done: false };
      }
      return { next_ep: null, next_air_date: '', done: true };
    }
    function renderEpSchedule() {
      const all = (advance && advance.eps) || [];
      const movie = segKind.get() === 'movie';
      if (movie || !all.length) {
        epFold.style.display = 'none';
        return;
      }
      // 只列订阅区间内的集：订阅 165-200 就列这 36 集，
      // 免得整季 200 集全铺出来，反而看不出这次要下哪几集。
      const from = numOrNull(fEpStart) || 0;
      const to = numOrNull(fEpEnd) || 0;
      let eps = all;
      let note = '';
      if (from || to) {
        const picked = all.filter((x) => (!from || x.ep >= from) && (!to || x.ep <= to));
        if (picked.length) {
          eps = picked;
        } else {
          note = '（订阅区间在这季播出表里没有对应集，下面列的是整季）';
        }
      }
      epFold.style.display = '';
      const airInfo = scopeAirInfo();
      const nextEp = airInfo.next_ep;
      const grid = el('div', 'pts-epgrid');
      for (const item of eps) {
        const row = el('div', 'pts-eprow' + (item.ep === nextEp ? ' next' : ''));
        // 一行放 5 个，格子里只留「第几集 + 哪天」；集名放 tooltip，不然全被省略号吃掉
        row.append(el('b', '', '第 ' + item.ep + ' 集'), el('span', 'pts-epdate', shortDay(item.air_date)));
        const nameText = item.name ? '《' + item.name + '》' : '';
        row.title = (item.ep === nextEp ? '下一集：' : '')
          + '第 ' + item.ep + ' 集 ' + longDay(item.air_date) + ' 播出' + nameText
          + (item.ep === nextEp ? '（推荐更新日）' : '');
        grid.append(row);
      }
      epBody.innerHTML = '';
      epBody.append(grid);
      const aired = !!airInfo.done;
      epSum.querySelector('.pts-muted').textContent =
        `第 ${eps[0].ep}~${eps[eps.length - 1].ep} 集 · 共 ${eps.length} 集`
        + (aired ? '（已全部播完）' : '播出表') + note;
    }
    sec1.append(g1, metaPicker.node, g1b, recommendWrap, recWarn, epFold);
    // 电影没有季/集概念，选了电影就把这两行收起来
    function applyKind() {
      const movie = segKind.get() === 'movie';
      seasonField.style.display = movie ? 'none' : '';
      g1b.style.display = movie ? 'none' : '';
      recommendWrap.style.display = movie ? 'none' : '';
      recWarn.style.display = 'none';
      renderEpSchedule();
    }
    applyKind();

    mainCol.append(sec1);

    // 站点选择（直接读取 MP）
    const sites = state.options.sites || [];
    // chosen=新建订阅时默认自带的站点（固定设置 site_ids），编辑时用订阅自己的
    const chosen = new Set(sub ? sub.site_ids || [] : (subDefaults.site_ids || []));
    // v1.10.87 常用站点分栏：固定设置里勾的「常用站点」默认展开，其余收进「非常用」
    const favSites = subDefaults.fav_site_ids || subDefaults.site_ids || [];
    const pickerWrap = el('div', 'pts-f');
    pickerWrap.style.marginTop = '12px';
    pickerWrap.append(el('span', '', `到哪些站点找资源（来自 MoviePilot，共 ${sites.length} 个）`));
    const picker = sitePicker(sites, chosen, sync, favSites);
    pickerWrap.append(picker.node);
    sec1.append(pickerWrap);

    // 下载器 / 保存目录（都自动读取 MoviePilot，换人用也不用改）
    const dlOptions = state.options.downloaders || [];
    const g1c = el('div', 'pts-grid2');
    g1c.style.marginTop = '12px';
    const fDownloader = select([{ value: '', label: 'MP 默认下载器' }].concat(
      dlOptions.map((d) => ({ value: d.name, label: d.name + '（' + d.type + '）' }))),
      sub ? sub.downloader_id : '');
    // 新建订阅默认带上上次用过的目录；有多个目录时自动弹出来让用户挑
    const lastDir = (state.options && state.options.default_save_path) || '';
    const fSavePath = savePathInput(sub ? sub.save_path : lastDir,
      '留空用下载器默认目录；填目录名=默认目录下建子文件夹',
      () => (state.options && state.options.save_paths) || [],
      { autoOpen: !sub });
    g1c.append(field('下载器', fDownloader), field('保存目录', fSavePath.node));
    sec1.append(g1c);

    const tglWrap = el('div', 'pts-bar');
    tglWrap.style.margin = '14px 0 0';
    tglWrap.style.gap = '22px';
    // 保存任务/保存并执行后自动启用：默认打开，用户想停用再点掉即可
    const tglEnabled = toggle('启用任务', true, sync);
    tglEnabled.node.title = '保存任务 / 保存并执行后任务自动启用，到点自动去找资源；不想追了可在任务卡片上停用';
    const tglNotify = toggle('发送通知', sub ? sub.notify !== false : true, sync);
    tglNotify.node.title = '下到资源后推到 MoviePilot 通知（QQ / 微信 / TG 等，取决于 MP 设置 → 通知）';
    const tglPack = toggle('优先整季包', sub ? sub.pack_first !== false : true, sync);
    tglPack.node.title = '库里还没有单集时，先找整季包一次盖住多集；库里已有单集就只补缺集，不重复下整季包。关掉则始终只按缺集下单集。';
    // 完结规格变通总开关，默认开；不需要的人关掉就严格按订阅规则
    const tglSeason = toggle('完结规格变通', sub ? sub.season_switch !== false : true, sync);
    tglSeason.node.title = '默认开启：我订阅的集数区间全部播完（TMDB 显示已全部播完）且站点里订阅规则的种子不全时，自动切到集数更全的 1080p / 4K 下载并通知原因；主站点实在没种时，去别的站点按已下载的规格补齐缺集，不用苦苦等待。关掉则严格按规则；还没播完 / 追更中不变通。';
    // 单条订阅的「到点自动删除」：默认关；全局开关打开时全部订阅都删，不看这里
    const tglAutoDel = toggle('到点自动删除', sub ? !!sub.auto_delete : false, sync);
    tglAutoDel.node.title = '只对这一条订阅生效（默认关闭）：下载满固定设置里的小时数（默认 48 小时）后，自动删除下载器里的种子任务和视频文件（含已入库的同名视频文件）；「已下载资源」台账保留，看后删了不会重复下载。固定设置里打开全局开关时全部订阅都删，不看这里。';
    tglWrap.append(tglEnabled.node, tglNotify.node, tglPack.node, tglSeason.node, tglAutoDel.node);
    sec1.append(tglWrap);
    // 说明默认收起，点一下才展开：不占版面，想看规则的人自己点
    const help = document.createElement('details');
    help.className = 'pts-fold';
    help.style.marginTop = '10px';
    const helpSum = document.createElement('summary');
    helpSum.append(el('span', '', '完结规格变通说明'));
    help.append(helpSum, el('div', 'pts-sec-desc',
      '这个开关默认开启，只用于「我订阅的集数区间已全部播完」（TMDB 显示已全部播完）、站点里符合订阅规则的种子不全的剧：播完后先读站点数据，比较订阅规则（如 1080p）和 4K 各有多少集，自动切到集数更全/齐全的规格下整季，并推送通知说明为什么变规则。切过去后只差 ≤3 集时，再按同一发布组用 1080p 或 4K 补齐，一轮下完且刮削格式一致；发布组认不出来、或缺 4 集以上不会混规格。默认尽量全在一个站点、同一发布组下载；这个站点实在没种时，才去其它订阅站点按「已下载规格」补齐缺集（下了 4K 就补 4K、下了 1080p 就补 1080p），跨站点发布组可以不同，规格保持一致就不会苦苦等待。订阅区间里还有没播的集（比如完美世界 280-338，第 289 集还没播）或整季包只是打包完结，都严格按订阅规则下载，不会变通；单站点、没开开关也同样严格按规则。不需要这种变通就关掉开关。'));
    sec1.append(help);

    // ② 资源规则：默认收起，不填就是不限（避免和 MP 订阅规则重复填一遍）
    const sec2 = document.createElement('details');
    sec2.className = 'pts-sec pts-fold';
    const sum2 = document.createElement('summary');
    sum2.className = 'pts-sec-h';
    sum2.append(el('h4', '', '资源规则'), el('span', 'pts-muted', '已按固定设置带出 · 点开可给这一条单独改'));
    sec2.append(sum2);
    const foldBody = el('div', 'pts-fold-body');
    sec2.append(foldBody);
    foldBody.append(el('div', 'pts-sec-desc', '不同类别同时满足，同一类别内任选其一；可按站点种子标签细分到音轨、画质增强、发布组、版本和完成数'));
    // 与「找资源」「固定设置」共用同一套控件：后端新增维度这里自动出现
    const ruleCtl = ruleControls(opts, rules, sync);
    foldBody.append(ruleCtl.node);
    // 固定设置已带出默认规则，就不再自动展开占版面；要改这一条自己点开
    mainCol.append(sec2);

    // ③ 执行时间（原「执行计划」）：默认跟着 TMDB 推荐时间走，也可切成自定义每天/每周
    const sec3 = el('div', 'pts-sec');
    const h3 = el('div', 'pts-sec-h');
    h3.append(el('h4', '', '执行时间'));
    sec3.append(h3, el('div', 'pts-sec-desc',
      'TMDB 查出的更新时间就是默认：那集哪天播，到点就去你勾选的站点找资源下载；也可自己定每周几点'));
    // 模式：按 TMDB 推荐时间（默认） / 自定义
    // 默认就是「按 TMDB 推荐时间」：只有用户自己选了每周固定星期 / 按间隔，才落到自定义
    const segMode = segmented([
      { value: 'recommend', label: '按 TMDB 推荐时间' },
      { value: 'custom', label: '自定义' },
    ], (sub && (sub.schedule_mode === 'weekly' || sub.schedule_mode === 'interval')) ? 'custom' : 'recommend',
      sync);
    const modeRow = el('div', 'pts-f');
    modeRow.style.marginBottom = '12px';
    modeRow.append(el('span', '', '模式'), segMode.node);
    sec3.append(modeRow);

    // 推荐模式下的说明条：第几集、哪天、每天几点自动搜
    const recModeHint = el('div', 'pts-warn tip');
    recModeHint.style.display = 'none';
    sec3.append(recModeHint);

    // 自定义：只按「每周指定星期」跑（已去掉「每天」，统一每周固定星期）
    const segRow = el('div', 'pts-f');
    segRow.style.marginBottom = '12px';
    segRow.append(el('span', '', '频率'), el('b', 'pts-f-val', '每周指定星期'));
    sec3.append(segRow);

    const g3 = el('div', 'pts-grid3');
    const fTime = textInput((sub && sub.schedule_time) || '19:00', 'time');
    const fWeekday = select(WEEKDAYS.map(([v, l]) => ({ value: v, label: l })),
      (sub && sub.schedule_weekday) || prevDayWeekday((sub && sub.recommend_date) || '') || 'mon');
    // 只有原本就是「每周指定星期」的订阅才保留自己定的星期；新建/从推荐切过来默认跟「TM 推荐日前一天」
    let weekdayTouched = !!(sub && sub.schedule_mode === 'weekly' && sub.schedule_weekday);
    fWeekday.addEventListener('change', () => { weekdayTouched = true; });
    const fInterval = textInput((sub && sub.schedule_interval) || 120, 'number');
    const wrapTime = field('时间', fTime);
    const wrapWeekday = field('星期', fWeekday);
    const wrapInterval = field('间隔（分钟）', fInterval);
    wrapTime.title = '每天几点去站点搜（推荐模式下从推荐更新日那天开始）';
    g3.append(wrapTime, wrapWeekday, wrapInterval);
    sec3.append(g3);

    const g3b = el('div', 'pts-grid2');
    g3b.style.marginTop = '12px';
    const fRetry = textInput(sub && sub.retry_interval !== undefined ? sub.retry_interval : 10,
      'number', '默认 10');
    const fWindow = textInput(sub && sub.retry_window !== undefined ? sub.retry_window : 120,
      'number', '默认 120');
    g3b.append(field('没更新时每几分钟再搜一次', fRetry), field('最多守候多少分钟', fWindow));
    sec3.append(g3b);

    const planHint = el('div', 'pts-hint');
    planHint.style.marginTop = '10px';
    sec3.append(planHint);
    mainCol.append(sec3);

    // 右侧配置摘要
    aside.append(el('div', 'pts-sum-title', '配置摘要'));
    const sum = {};
    for (const [key, label] of [['name', '任务名'], ['sites', '站点'], ['tmdb', 'TMDB 作品'],
      ['downloader', '下载器'], ['target', '保存到'], ['rules', '资源规则'], ['plan', '执行时间'],
      ['eps', '集数'], ['recommend', '推荐更新'], ['notify', '通知'], ['status', '状态']]) {
      const row = el('div', 'pts-sum-row');
      row.append(el('span', '', label), el('b', '', '—'));
      sum[key] = row.querySelector('b');
      if (key === 'tmdb') sum.tmdbRow = row;
      if (key === 'recommend') sum.recommendRow = row;
      aside.append(row);
    }
    const sumHint = el('div', 'pts-hint');
    sumHint.style.marginTop = '14px';
    sumHint.textContent = '保存后调度器会立即重排任务；命中资源会自动提交到指定下载器，并在「运行记录」里留痕。';
    aside.append(sumHint);

    form.append(body);
    ov.append(form);
    ov.addEventListener('click', (e) => { if (e.target === ov) closeForm(); });
    btnClose.addEventListener('click', closeForm);
    document.addEventListener('keydown', escClose);

    function closeForm() {
      document.removeEventListener('keydown', escClose);
      ov.remove();
      if (activeOverlay === ov) activeOverlay = null;
    }
    function escClose(e) { if (e.key === 'Escape') closeForm(); }

    // 规则控件自己在 ruleControls 里绑了 onChange=sync，不用再列一遍
    const syncBound = [fName, fSeason, fEpStart, fEpEnd, fRecommend, fSavePath.input,
      fTime, fInterval, fRetry, fWindow, fDownloader, fWeekday];
    for (const node of syncBound) {
      node.addEventListener('input', sync);
      node.addEventListener('change', sync);
    }
    // 改了集数区间就得重列播出表，否则表里还是整季的集
    fEpStart.addEventListener('change', renderEpSchedule);
    fEpEnd.addEventListener('change', renderEpSchedule);

    function sync() {
      const recMode = segMode.get() === 'recommend';
      const mode = 'weekly';                 // 自定义只按每周指定星期（已去掉「每天」）
      // 推荐模式：只要「每天几点」；频率/星期/间隔都收起来，由推荐更新日驱动
      segRow.style.display = recMode ? 'none' : '';
      wrapTime.style.display = '';
      wrapWeekday.style.display = (!recMode && mode === 'weekly') ? '' : 'none';
      wrapInterval.style.display = 'none';  // UI 不再提供「按间隔」，保留字段兼容老数据
      const retry = Number(fRetry.value) || 0;
      const win = Number(fWindow.value) || 0;
      const retryText = retry && win
        ? `；搜到就下，没更新就每 ${retry} 分钟再搜一次，最多守 ${win} 分钟`
        : '；只按计划搜一次，没更新就等下次';
      const tail = '。每轮只补「下一个还没下到的集」，下过的（含你删掉的）不会再下。';
      const recDate = fRecommend.value.trim();
      const airInfo = scopeAirInfo();
      const nextEpRec = airInfo.next_ep;
      const finishedRec = !!airInfo.done;
      if (recMode) {
        const epName = nextEpRec ? `第 ${nextEpRec} 集` : '下一集';
        const day = recDate ? shortDay(recDate) : '';
        recModeHint.style.display = '';
        if (finishedRec) {
          // 整季播完（如 Doctor X 12/12）：没有下一集可等，就继续每天补没下到的集
          recModeHint.textContent = `TMDB 上这一季已经播完：每天 ${fTime.value || '19:00'} 到勾选站点补还没下到的集，下齐就停。`;
        } else if (day) {
          recModeHint.textContent = `按 TMDB 推荐时间：${epName} ${day} 更新后，每天 ${fTime.value || '19:00'} 自动去勾选站点搜，播完当天就能抓种。`;
        } else {
          recModeHint.textContent = `TMDB 还没给这一季的播出日：照样每天 ${fTime.value || '19:00'} 到点守候，出种就下，保存后会自动补上日期。`;
        }
        planHint.textContent = (day && !finishedRec
          ? `从 ${longDay(recDate)} 起，每天 ${fTime.value || '19:00'} 到勾选站点搜资源`
          : `每天 ${fTime.value || '19:00'} 到勾选站点搜资源（推荐日未知时按每天守候）`)
          + retryText + tail;
      } else {
        recModeHint.style.display = 'none';
        // 默认星期 = TM 推荐日的前一天；用户自己改过就不动
        if (!weekdayTouched) {
          const wd = prevDayWeekday((fRecommend.value || '').trim()
            || (advance && advance.next_air_date) || (advance && advance.last_air_date) || '');
          if (wd) fWeekday.value = wd;
        }
        planHint.textContent = scheduleText(mode, fTime.value, fWeekday.value, fInterval.value)
          + retryText + tail;
      }

      const domains = picker.get();
      sum.name.textContent = fName.value.trim() || '未填写';
      sum.name.className = fName.value.trim() ? '' : 'warn';
      const names = domains.map((d) => (sites.find((s) => s.domain === d) || {}).name || d);
      sum.sites.textContent = domains.length
        ? (names.slice(0, 3).join('、') + (names.length > 3 ? ` 等 ${names.length} 个` : ''))
        : '未选择';
      sum.sites.className = domains.length ? '' : 'warn';

      const dl = dlOptions.find((d) => d.name === fDownloader.value);
      sum.downloader.textContent = dl ? dl.name + '（' + dl.type + '）' : 'MP 默认';
      const path = fSavePath.input.value.trim();
      const dlBase = dl && dl.save_path ? String(dl.save_path).replace(/\/+$/, '') : '';
      fSavePath.input.placeholder = dlBase
        ? '留空用：' + dlBase + '；填目录名=其下建子文件夹'
        : '留空用下载器默认目录；填目录名=默认目录下建子文件夹';
      // 填相对名（如「观影」）时说明会落在默认目录下的子文件夹，避免误以为不生效
      const resolved = !path ? ''
        : (path.startsWith('/')
          ? path
          : (dlBase ? dlBase + '/' + path.replace(/^\/+/, '')
                    : '下载器默认目录/' + path.replace(/^\/+/, '')));
      sum.target.textContent = resolved || (dlBase ? dlBase + '（默认）' : '下载器默认目录');

      const rr = collectRules();
      sum.rules.textContent = rulesSummary(rr) || '不限（推荐）';
      // TMDB 作品：让人在保存前就能确认「选的是动漫还是真人」
      const meta = metaPicker.current;
      const metaTotal = metaPicker.count;
      if (meta) {
        const bits = [meta.meta_title || sum.name.textContent];
        if (meta.is_anim) bits.push('动画');
        else if (meta.kind !== 'movie') bits.push('真人');
        if (meta.year) bits.push(meta.year);
        if (meta.total_eps) bits.push(meta.total_eps + ' 集');
        if (metaTotal > 1) bits.push('另有 ' + (metaTotal - 1) + ' 个同名');
        sum.tmdb.textContent = bits.join(' · ');
        sum.tmdb.className = '';
        sum.tmdbRow.title = metaTotal > 1
          ? 'TMDB 里还有 ' + (metaTotal - 1) + ' 个同名作品，认错就点上面那行的「更换」挑'
          : '已按 TMDB 条目锁定海报与总集数';
      } else {
        sum.tmdb.textContent = fName.value.trim() ? '未关联，按名字搜' : '—';
        sum.tmdb.className = fName.value.trim() ? 'warn' : '';
      }
      sum.plan.textContent = recMode
        ? (finishedRec
          ? `已完结，每天 ${fTime.value || '19:00'} 补没下到的集`
          : `按推荐时间（${recDate ? shortDay(recDate) + ' 起' : '日期待补'}），每天 ${fTime.value || '19:00'}`)
        : scheduleText(mode, fTime.value, fWeekday.value, fInterval.value)
          + (retry && win ? `，没更新 ${retry} 分钟后再搜` : '');
      const a = numOrNull(fEpStart);
      const b = numOrNull(fEpEnd);
      const season = numOrNull(fSeason);
      const parts = [];
      if (season) parts.push(`第 ${season} 部`);
      if (a || b) {
        const from = a || 1;
        const to = b || 0;
        const span = to && to >= from ? to - from + 1 : 0;
        // 「第 10 ~ 30 集（共 21 集）· 已下 11 集」：卡片上的三个数字都从这里来，
        // 里面填多少、外面就显示多少，不用自己算
        parts.push(`第 ${from} ~ ${b ?? '∞'} 集` + (span ? `（共 ${span} 集）` : ''));
      }
      if (!parts.length && meta && meta.total_eps) {
        parts.push(`共 ${meta.total_eps} 集`
          + ((meta.season_count || 0) > 1 ? ` · ${meta.season_count} 季` : ''));
      }
      // 媒体库已有几集入库：保存时会自动跳过，只补其它集
      const lib = (advance && advance.library_eps) || [];
      const doneInScope = sub ? Number(sub.scope_done || 0) : 0;
      const highInScope = sub ? Number(sub.scope_high || 0) : 0;
      // 摘要和卡片同口径：集数 + 下到第几集，从中间订阅的人一眼看出进度到哪
      if (doneInScope) {
        parts.push(highInScope
          ? `已下 ${doneInScope} 集（到第 ${highInScope} 集）`
          : `已下 ${doneInScope} 集`);
      }
      sum.eps.textContent = parts.length ? parts.join(' · ') : '不限';
      sum.eps.title = '已下过的集（包括看完删掉腾空间的）不会再下第二次；'
        + (lib.length ? `媒体库现在有 ${lib.length} 集入库，保存时自动跳过` : '保存时先读媒体库，只补没入库的集');
      // 推荐更新日：写「2026年11月21日 · 第 21 集」，不再用 11/21 这种和集数撞车的写法
      const rec = fRecommend.value.trim();
      const finished = !!airInfo.done;
      if (rec) {
        const epText = airInfo.next_ep ? `第 ${airInfo.next_ep} 集`
          : (finished ? '已完结' : '');
        sum.recommend.textContent = [longDay(rec), epText].filter(Boolean).join(' · ');
        sum.recommend.className = '';
        if (sum.recommendRow) {
          sum.recommendRow.title = airInfo.next_air_date
            ? 'TMDB 显示第 ' + airInfo.next_ep + ' 集 ' + longDay(airInfo.next_air_date) + ' 播出；可自己改'
            : (finished ? 'TMDB 上我订阅的集数已经播完，日期只是最后一次更新；仍会每天补缺的集'
                        : '推荐更新时间，可自己改');
        }
      } else {
        sum.recommend.textContent = 'TMDB 暂无播出日 · 每天守候';
        sum.recommend.className = '';
        if (sum.recommendRow) {
          sum.recommendRow.title = 'TMDB 上没有这一季的播出日期（可能还没定档）。'
            + '插件照样每天到点去站点搜，出种就下；也可以在这里自己填一个日期。';
        }
      }
      // ⑥ 推荐时间选错提醒：TMDB 说 11/21 就播了，用户却选了 11/22，当场提醒
      let wText = '';
      let wCls = 'pts-warn';
      const nextAir = airInfo.next_air_date || '';
      const nextEp = airInfo.next_ep;
      if (rec && nextAir && segKind.get() !== 'movie') {
        const late = dayDiff(nextAir, rec);
        const epName = nextEp ? `第 ${nextEp} 集` : '下一集';
        if (late > 0) {
          wText = `TMDB 上${epName} ${shortDay(nextAir)} 就播了，你选的是 ${shortDay(rec)}，晚了 ${late} 天。`
            + '免费种子大多播出当天就出，晚一天既抢不到免费、又多等一天——'
            + `建议改成 ${nextAir}。`;
        } else if (late < 0) {
          wCls = 'pts-warn tip';
          wText = `${epName}要 ${shortDay(nextAir)} 才播，选 ${shortDay(rec)} 到时候站点还没资源，`
            + '等它更新那天再搜更省事。';
        } else {
          wCls = 'pts-warn ok';
          wText = `和 TMDB 播出日一致（${shortDay(nextAir)}），当天就能补这一集。`;
        }
      }
      recWarn.className = wCls;
      recWarn.style.display = wText ? '' : 'none';
      recWarn.textContent = wText;
      sum.notify.textContent = tglNotify.get() ? '下到资源后推送到 MP 通知' : '不推送';
      sum.status.textContent = tglEnabled.get() ? '保存后立即启用' : '保存为停用';
    }

    function collectRules() {
      return ruleCtl.collect();
    }

    function rulesSummary(rr) {
      const out = [];
      for (const { key } of RULE_CHIP_KEYS) {
        const labels = (opts[key] || []).filter((o) => (rr[key] || []).includes(o.value))
          .map((o) => o.label.split(' / ')[0]);
        if (labels.length) out.push(labels.join(' / '));
      }
      for (const { key } of RULE_SELECT_KEYS) {
        const hit = (opts[key] || []).find((o) => o.value === rr[key]);
        if (hit && rr[key] !== 'any') out.push(hit.label);
      }
      if (rr.min_size_gb || rr.max_size_gb) {
        out.push(`体积 ${rr.min_size_gb ?? 0}~${rr.max_size_gb ?? '∞'} GB`);
      }
      if (rr.min_seeders) out.push(`做种 ≥ ${rr.min_seeders}`);
      if (rr.min_grabs) out.push(`完成 ≥ ${rr.min_grabs}`);
      return out.join(' · ');
    }

    async function save(thenRun) {
      err.classList.remove('on');
      // ⑥ 保存前再拦一次：推荐日比 TMDB 播出日还晚，说明多半是手滑选错，
      //    直接问要不要改成真实播出日（用户原话：怕错过免费种子和观影时间）。
      const airDate = scopeAirInfo().next_air_date || '';
      const recDate = fRecommend.value.trim();
      if (airDate && recDate && segKind.get() !== 'movie') {
        const late = dayDiff(airDate, recDate);
        if (late > 0) {
          const epName = scopeAirInfo().next_ep ? `第 ${scopeAirInfo().next_ep} 集` : '下一集';
          const fix = confirm(`提醒：TMDB 上${epName} ${airDate} 就播出了，`
            + `你选的推荐更新日是 ${recDate}（晚 ${late} 天）。\n\n`
            + '免费种子大多播出当天就出，晚一天很可能就错过免费期。\n\n'
            + `点「确定」按 ${airDate} 保存；点「取消」回表单自己改。`);
          if (fix) fRecommend.value = airDate;
        }
      }
      const payload = {
        id: sub ? sub.id : '',
        name: fName.value.trim(),
        kind: segKind.get(),
        season: segKind.get() === 'movie' ? null : numOrNull(fSeason),
        // 点选过候选就按 TMDB ID 保存，后端不再按名字猜
        tmdb_id: metaPicker.current ? metaPicker.current.tmdb_id : null,
        site_ids: picker.get(),
        include_words: '',
        exclude_words: '',
        ep_start: numOrNull(fEpStart),
        ep_end: numOrNull(fEpEnd),
        rules: collectRules(),
        pack_first: tglPack.get(),
        season_switch: tglSeason.get(),
        auto_delete: tglAutoDel.get(),
        downloader_id: fDownloader.value,
        qb_category: '',
        save_path: fSavePath.input.value.trim(),
        schedule_mode: segMode.get() === 'recommend' ? 'recommend' : 'weekly',
        schedule_time: fTime.value || '19:00',
        schedule_weekday: fWeekday.value,
        schedule_interval: Number(fInterval.value) || 120,
        retry_interval: Number(fRetry.value) || 0,
        retry_window: Number(fWindow.value) || 0,
        notify: tglNotify.get(),
        enabled: tglEnabled.get(),
        // 推荐更新日（用户可改）+ 媒体库已入库集数（保存时并入台账，订阅只补缺失的）
        recommend_date: fRecommend.value.trim(),
        library_eps: (advance && advance.library_eps) || [],
      };
      // 校验失败要让用户一定看见：滚动到错误条并抖动；站点没勾时把站点框标红
      const showErr = (msg, target) => {
        err.textContent = msg;
        err.classList.remove('on');
        void err.offsetWidth;  // 重置动画
        err.classList.add('on');
        err.scrollIntoView({ block: 'center', behavior: 'smooth' });
        if (target) {
          target.classList.remove('flash');
          void target.offsetWidth;
          target.classList.add('flash');
          setTimeout(() => target.classList.remove('flash'), 2500);
        }
      };
      if (!payload.name) {
        showErr('请填写订阅名称（同时作为搜索关键词）', fName);
        fName.focus();
        return;
      }
      if (!payload.site_ids.length) {
        showErr('还没勾选站点：请在下方站点列表至少勾 1 个，再点保存', picker.node);
        return;
      }
      const btn = thenRun ? btnRun : btnSave;
      const label = btn.querySelector('span');
      const old = label.textContent;
      btnSave.disabled = btnRun.disabled = true;
      label.textContent = thenRun ? '执行中…' : '保存中…';
      try {
        const r = await call('POST', 'sub', payload);
        if (!r.ok) {
          showErr(r.message || '保存失败');
          return;
        }
        const savedId = (r.item || {}).id || payload.id;
        // 刚填的保存目录进本地下拉，下次新建订阅直接能选
        if (payload.save_path && state.options) {
          const list = state.options.save_paths || (state.options.save_paths = []);
          if (!list.includes(payload.save_path)) list.unshift(payload.save_path);
          state.options.default_save_path = payload.save_path;
        }
        if (!thenRun) {
          closeForm();
          await reloadSubs();
          switchTab('subs');
          return;
        }
        const rr = await call('POST', 'sub/run', { id: savedId });
        closeForm();
        await reloadAll();
        switchTab('subs');
        // 立即执行是后台跑的，请求回来时本轮结果还没产生。以前这里拿
        // rr.last（全局最新一条日志）当结果弹，会串成别的订阅的记录。
        // 现在只回执「已开始」，真正结果走订阅通知 / 运行记录。
        const runName = (rr.item || {}).name || payload.name || '';
        if (!rr.ok) {
          alert('已保存，但执行失败：' + (rr.message || '未知错误'));
        } else if (rr.running === false) {
          alert('已保存「' + runName + '」；这条订阅已有一轮在执行中，结果稍后按订阅通知发送。');
        } else {
          alert('已保存「' + runName + '」，已在后台开始执行一轮。\n'
            + '本轮结果完成后会通过订阅通知发给你，运行记录里也会留痕。');
        }
      } catch (e) {
        showErr(String(e && e.message ? e.message : e));
      } finally {
        btnSave.disabled = btnRun.disabled = false;
        label.textContent = old;
      }
    }
    btnSave.addEventListener('click', () => save(false));
    btnRun.addEventListener('click', () => save(true));

    activeOverlay = ov;
    document.body.append(ov);
    sync();
    fName.focus();
  }

  // -------------------------------------------------------------- 复用控件
  function chipGroup(options, values, onChange) {
    const chosen = new Set(values || []);
    const node = el('div', 'pts-chips');
    for (const opt of options) {
      const b = button(opt.label, () => {
        if (chosen.has(opt.value)) chosen.delete(opt.value); else chosen.add(opt.value);
        b.classList.toggle('on', chosen.has(opt.value));
        if (onChange) onChange();
      }, 'pts-chip' + (chosen.has(opt.value) ? ' on' : ''));
      b.dataset.v = opt.value;
      node.append(b);
    }
    return { node, get: () => Array.from(chosen), set: (list) => {
      chosen.clear();
      for (const v of list || []) chosen.add(v);
      for (const b of node.children) b.classList.toggle('on', chosen.has(b.dataset.v));
    } };
  }

  // 资源规则控件：订阅表单 / 找资源 / 固定设置共用同一套。
  // 新增维度只要在后端 RULE_OPTIONS 加一组，再往这三张表里登记，三处自动同步。
  const RULE_CHIP_KEYS = [
    { key: 'resolutions', label: '分辨率' },
    { key: 'codecs', label: '编码' },
    { key: 'sources', label: '来源' },
    { key: 'audio', label: '音轨' },
    { key: 'effect', label: '画质增强' },
  ];
  const RULE_SELECT_KEYS = [
    { key: 'subtitle', label: '字幕要求' },
    { key: 'promotion', label: '促销要求' },
    { key: 'hdr', label: 'HDR 要求' },
    { key: 'group', label: '发布组' },
    { key: 'edition', label: '版本' },
  ];
  const RULE_NUM_KEYS = [
    { key: 'min_size_gb', label: '最小体积 GB', step: '0.1' },
    { key: 'max_size_gb', label: '最大体积 GB', step: '0.1' },
    { key: 'min_seeders', label: '最少做种', step: '1' },
    { key: 'min_grabs', label: '最少完成', step: '1' },
  ];
  function ruleControls(opts, rules, onChange) {
    opts = opts || {}; rules = rules || {};
    const node = el('div');
    const chips = {}, sels = {}, nums = {};
    for (const { key, label } of RULE_CHIP_KEYS) {
      const row = el('div', 'pts-f');
      row.style.marginBottom = '10px';
      row.append(el('span', '', label));
      const g = chipGroup(opts[key] || [], rules[key] || [], onChange);
      chips[key] = g; row.append(g.node); node.append(row);
    }
    const grid = el('div', 'pts-grid3');
    grid.style.marginTop = '4px';
    for (const { key, label } of RULE_SELECT_KEYS) {
      const s = select(opts[key] || [], rules[key] || 'any');
      s.addEventListener('change', () => { if (onChange) onChange(); });
      sels[key] = s; grid.append(field(label, s));
    }
    for (const { key, label, step } of RULE_NUM_KEYS) {
      const n = textInput(rules[key] ?? '', 'number', '不限');
      if (step) n.step = step;
      n.addEventListener('input', () => { if (onChange) onChange(); });
      nums[key] = n; grid.append(field(label, n));
    }
    node.append(grid);
    const collect = () => {
      const out = {};
      for (const k of Object.keys(chips)) out[k] = chips[k].get();
      for (const k of Object.keys(sels)) out[k] = sels[k].value;
      for (const k of Object.keys(nums)) {
        const v = String(nums[k].value || '').trim();
        out[k] = v === '' ? null : Number(v);
      }
      return out;
    };
    const isEmpty = () => !Object.values(collect()).some((v) => Array.isArray(v) ? v.length
      : (v !== undefined && v !== null && v !== '' && v !== 'any'));
    return { node, collect, isEmpty };
  }
  // 把 collect() 的结果压成「真正填了规则」的对象：找资源/固定设置提交时用，
  // 空值、'any'、null 一律不带，后端 parse_rules 拿到的就是一份干净规则。
  function effectiveRules(r) {
    const out = {};
    for (const [k, v] of Object.entries(r || {})) {
      if (Array.isArray(v)) { if (v.length) out[k] = v; }
      else if (v !== null && v !== undefined && v !== '' && v !== 'any') out[k] = v;
    }
    return out;
  }

  function segmented(options, value, onChange) {
    const node = el('div', 'pts-seg');
    let cur = options.some((o) => o.value === value) ? value : (options[0] || {}).value;
    const btns = [];
    for (const opt of options) {
      const b = button(opt.label, () => {
        cur = opt.value;
        for (const x of btns) x.classList.toggle('on', x.dataset.v === cur);
        if (onChange) onChange();
      }, 'pts-seg-btn' + (opt.value === cur ? ' on' : ''));
      b.dataset.v = opt.value;
      btns.push(b);
      node.append(b);
    }
    const set = (v) => {
      if (!options.some((o) => o.value === v)) return;
      cur = v;
      for (const x of btns) x.classList.toggle('on', x.dataset.v === cur);
    };
    return { node, get: () => cur, set };
  }

  function toggle(text, checked, onChange) {
    const wrap = el('label', 'pts-tgl');
    let on = !!checked;
    const sw = el('button', 'pts-switch' + (on ? ' on' : ''));
    sw.type = 'button';
    sw.append(el('span'));
    const apply = (v) => {
      on = !!v;
      sw.classList.toggle('on', on);
    };
    sw.addEventListener('click', (e) => {
      e.preventDefault();
      apply(!on);
      if (onChange) onChange();
    });
    wrap.append(sw, el('span', '', text));
    return { node: wrap, get: () => on, set: apply };
  }

  // favSites：常用站点域名数组（来自固定设置里勾的「常用站点」）。
  // 有常用站点时分成两栏：常用（默认展开）+ 非常用（收起）；没有就平铺全部（固定设置用它配常用）。
  // opts.mode==='fix' 时是「固定设置」模式：chosen 表示常用站点，每个常用站点旁再多勾
  // 「默认自带」（defaultSites），决定新建订阅/找资源时是否自动勾上。订阅/找资源用默认模式。
  function sitePicker(sites, chosen, onChange, favSites, opts) {
    opts = opts || {};
    const fixMode = opts.mode === 'fix';
    const defSites = opts.defaultSites || new Set();   // fix 模式下：默认自带站点集合
    const node = el('div', 'pts-picker');
    const bar = el('div', 'pts-picker-bar');
    const search = textInput('', 'text', '搜索站点名称');
    const count = el('span', 'pts-muted');
    const mkMini = (label, fn) => {
      const b = button(label, fn, 'ghost');
      b.style.fontSize = '12px';
      return b;
    };
    const btnAll = mkMini('全选', () => {
      sites.forEach((s) => { if (s.is_active !== false) chosen.add(s.domain); });
      // 全选进常用栏的站点，默认也全部设为默认自带（固定设置里一键常用即默认）
      if (fixMode) sites.forEach((s) => { if (s.is_active !== false) defSites.add(s.domain); });
      paint(true);
    });
    const btnNone = mkMini('清空', () => { chosen.clear(); if (fixMode) defSites.clear(); paint(true); });
    bar.append(search, count, btnAll, btnNone);
    const body = el('div', 'pts-picker-body');
    node.append(bar, body);

    const boxes = {};
    const defBoxes = {};
    const rows = [];

    // 一栏站点：标题 + 网格。fixMode 的常用栏里每行是 div，站名勾选和「默认自带」勾选分开。
    function mkGroup(items, label, isFav) {
      const wrap = el('div', 'pts-site-group');
      if (label) wrap.append(el('div', 'pts-site-group-h', label));
      const grid = el('div', 'pts-sites');
      wrap.append(grid);
      for (const site of items) {
        const text = (site.name + ' ' + site.domain).toLowerCase();
        if (fixMode && isFav) {
          // 固定设置·常用站点栏：站名勾选 + 「默认自带」子勾选分开，不互相干扰
          const row = el('div', 'pts-site pts-site-fix');
          row.dataset.text = text;
          const main = el('label', 'pts-site-main');
          const cb = document.createElement('input');
          cb.type = 'checkbox';
          cb.checked = chosen.has(site.domain);
          cb.addEventListener('change', () => {
            if (cb.checked) chosen.add(site.domain); else { chosen.delete(site.domain); defSites.delete(site.domain); }
            if (fixMode) reflow(); else paint();
          });
          boxes[site.domain] = cb;
          main.append(cb, el('span', 'nm', site.name));
          const dlab = el('label', 'pts-site-def');
          dlab.title = '新建订阅 / 找资源时自动勾选这个站点';
          const dc = document.createElement('input');
          dc.type = 'checkbox';
          dc.checked = defSites.has(site.domain);
          dc.addEventListener('change', () => {
            if (dc.checked) defSites.add(site.domain); else defSites.delete(site.domain);
            paint();
          });
          defBoxes[site.domain] = dc;
          dlab.append(dc, el('span', '', '默认自带'));
          row.append(main, dlab);
          grid.append(row);
          rows.push(row);
          continue;
        }
        // 非常用栏 / 订阅·找资源页：整行 label，点击即勾选
        const row = el('label', 'pts-site');
        row.dataset.text = text;
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = chosen.has(site.domain);
        cb.addEventListener('change', () => {
          if (cb.checked) chosen.add(site.domain); else chosen.delete(site.domain);
          // 从常用栏取消勾选时，默认自带也一并清掉，避免留着看不见的默认值
          if (fixMode && !cb.checked) defSites.delete(site.domain);
          if (fixMode) reflow(); else paint();
        });
        boxes[site.domain] = cb;
        // 只显示站名：域名、是否可索引都不再露出
        row.append(cb, el('span', 'nm', site.name));
        grid.append(row);
        rows.push(row);
      }
      return wrap;
    }

    const favSet = new Set((favSites || []).map((d) => String(d)));
    // 已勾选的站点也放进常用栏：订阅里选了非常用站点时，下次打开得让用户能看见（否则收在折叠里看不见）
    for (const d of chosen) favSet.add(String(d));
    const favs = sites.filter((s) => favSet.has(String(s.domain)));
    const others = sites.filter((s) => !favSet.has(String(s.domain)));
    const hasFav = (favSites || []).length > 0;

    // v1.10.88 固定设置（fix 模式）实时重排：勾非常用站点立即跳上常用栏、取消立即跳回，
    // 不用保存重进。分组完全跟着 chosen 走，并保留「非常用」折叠展开状态和搜索过滤。
    let foldOpen = false;
    function reflow() {
      if (!fixMode) return;
      const f = sites.filter((s) => chosen.has(s.domain));
      const o = sites.filter((s) => !chosen.has(s.domain));
      const kw = search.value.trim().toLowerCase();
      body.innerHTML = '';
      rows.length = 0;
      for (const k of Object.keys(boxes)) delete boxes[k];
      for (const k of Object.keys(defBoxes)) delete defBoxes[k];
      if (f.length) body.append(mkGroup(f, '常用站点', true));
      if (!f.length) {
        // 还没配任何常用站点：平铺全部，方便一口气勾
        body.append(mkGroup(sites, ''));
      } else if (o.length) {
        const det = document.createElement('details');
        det.className = 'pts-sites-fold';
        det.open = foldOpen;
        det.addEventListener('toggle', () => { foldOpen = det.open; });
        const sum = document.createElement('summary');
        sum.append(el('span', '', `非常用站点（${o.length}）`));
        det.append(sum);
        det.append(mkGroup(o, ''));
        body.append(det);
      }
      if (kw) for (const row of rows) row.style.display = (row.dataset.text || '').includes(kw) ? '' : 'none';
      count.textContent = `常用 ${chosen.size} · 默认自带 ${defSites.size}`;
      if (onChange) onChange();
    }

    if (fixMode) {
      // 固定设置：实时分组渲染
      reflow();
    } else if (hasFav && favs.length) {
      // 常用站点：默认展开
      body.append(mkGroup(favs, '常用站点', true));
      if (others.length) {
        // 非常用站点：默认收起，想用再点开
        const det = document.createElement('details');
        det.className = 'pts-sites-fold';
        const sum = document.createElement('summary');
        sum.append(el('span', '', `非常用站点（${others.length}）`));
        det.append(sum);
        det.append(mkGroup(others, ''));
        body.append(det);
      }
    } else {
      // 没配常用站点（或固定设置里）：平铺全部，方便一口气勾
      body.append(mkGroup(sites, ''));
    }

    function paint(full, silent) {
      if (full) {
        for (const [domain, cb] of Object.entries(boxes)) cb.checked = chosen.has(domain);
        for (const [domain, dc] of Object.entries(defBoxes)) dc.checked = defSites.has(domain);
      }
      count.textContent = fixMode
        ? `常用 ${chosen.size} · 默认自带 ${defSites.size}`
        : `已选 ${chosen.size}`;
      if (onChange && !silent) onChange();
    }

    search.addEventListener('input', () => {
      const kw = search.value.trim().toLowerCase();
      for (const row of rows) {
        row.style.display = !kw || (row.dataset.text || '').includes(kw) ? '' : 'none';
      }
    });

    paint(true, true);
    return {
      node,
      get: () => Array.from(chosen),
      getDefaults: () => (fixMode ? Array.from(defSites) : Array.from(chosen)),
      // 「找资源」切换订阅时，把这条订阅的站点一次性勾上（传空数组就是全清）
      set: (list) => {
        chosen.clear();
        for (const d of list || []) chosen.add(d);
        paint(true, true);
      },
    };
  }

  // -------------------------------------------------------------- 找资源
  function renderSearch(container) {
    // 找资源是左侧导航栏的独立一页，容器由 mountUI 传进来（以前是插件页里的一个 tab）
    const p = container || panels.search;
    if (!p) return;
    p.innerHTML = '';
    if (!state.options) return;

    const card = el('div', 'pts-sec');
    const h = el('div', 'pts-sec-h');
    h.append(el('h4', '', '搜站点资源'));
    card.append(h, el('div', 'pts-sec-desc',
      '填关键词（会先到 TMDB 认准是哪个作品）、勾站点，搜到直接挑一条提交到下载器；不建订阅，也不影响任何任务的补搜进度。除按作品搜索外还会按关键词直搜站点，站点「浏览」里能收到的资源都会列出来；结果默认按最新集在前一集一集排，符合规则与认准作品的仍排最前，也可以用「排序」下拉切换'));

    const g = el('div', 'pts-grid3');
    const fKeyword = textInput('', 'text', '剧名 / 关键词（会先到 TMDB 认一下作品）');
    const dlOptions = [{ value: '', label: 'MP 默认下载器' }].concat(
      (state.options.downloaders || []).map((d) => ({ value: d.name, label: d.name })));
    const fDownloader = select(dlOptions, '');
    // 直接下载和订阅共用同一份目录记忆：默认上次用过的，多个目录自动弹出选
    const lastDir = (state.options && state.options.default_save_path) || '';
    const fSavePath = savePathInput(lastDir,
      '留空用下载器默认目录；填目录名=默认目录下建子文件夹',
      () => (state.options && state.options.save_paths) || [],
      { autoOpen: true });
    g.append(field('关键词', fKeyword), field('下载器', fDownloader), field('保存目录', fSavePath.node));
    card.append(g);

    // 和订阅一样对接 TMDB：先认准是哪个作品（动漫版 / 真人版），再按它的标题去站点搜
    const metaPicker = createMetaPicker({
      request: call,
      input: fKeyword,
      kind: () => 'series',
      emptyText: 'TMDB 没找到同名作品，直接按关键词搜也行',
      onPick: (m, auto) => {
        // 只有用户点选才把关键词换成标准标题；自动匹配不动输入框，免得打断打字
        if (!auto && m && m.meta_title && m.meta_title !== fKeyword.value.trim()) {
          fKeyword.value = m.meta_title;
        }
      },
    });
    card.append(metaPicker.node);

    const sites = state.options.sites || [];
    // 默认勾「固定设置」里的默认自带站点；没设就一个都不勾，避免一上来对 60 个站全量搜索
    const chosen = new Set((state.options.defaults || {}).site_ids || []);
    // v1.10.87 常用站点分栏：固定设置勾的「常用站点」默认展开，其余收进「非常用」
    const favSites = (state.options.defaults || {}).fav_site_ids
      || (state.options.defaults || {}).site_ids || [];
    const pickerWrap = el('div', 'pts-f');
    pickerWrap.style.marginTop = '12px';
    pickerWrap.append(el('span', '', '搜索站点'));
    const picker = sitePicker(sites, chosen, undefined, favSites);
    pickerWrap.append(picker.node);
    card.append(pickerWrap);

    // 资源规则：和订阅页同一套，填了就按它过滤/标注「符合规则」，不填就是不限。
    // 找资源也能临时按 1080p / H.265 / WEB-DL 挑，不必先建订阅。
    const ruleOpts = state.options.rule_options || {};
    const ruleSec = document.createElement('details');
    ruleSec.className = 'pts-sec pts-fold';
    const ruleSum = document.createElement('summary');
    ruleSum.className = 'pts-sec-h';
    ruleSum.append(el('h4', '', '资源规则'), el('span', 'pts-muted', '已按固定设置带出 · 点开可临时改，不填就是不限'));
    ruleSec.append(ruleSum);
    const ruleBody = el('div', 'pts-fold-body');
    ruleSec.append(ruleBody);
    ruleBody.append(el('div', 'pts-sec-desc', '不同类别同时满足，同一类别内任选其一；只影响这里的筛选和排序，不改任何订阅；可按站点种子标签细分到音轨 / 画质 / 发布组 / 版本 / 完成数'));
    // 与订阅表单共用同一套规则控件，维度永远一致；初始值取「固定设置」的默认规则
    const searchRuleCtl = ruleControls(
      ruleOpts, effectiveRules((state.options.defaults || {}).rules || {}), null);
    ruleBody.append(searchRuleCtl.node);
    // 固定设置里已经设好默认规则，找资源页也不自动展开这一大块，不占版面
    card.append(ruleSec);
    p.append(card);

    const actionBar = el('div', 'pts-bar');
    const status = el('span', 'pts-muted', '');
    const resultBox = el('div');
    const btnSearch = button('', async () => {
      const domains = picker.get();
      if (!domains.length) { status.textContent = '请至少勾选一个站点'; return; }
      btnSearch.disabled = true;
      status.textContent = '正在到站点搜索…';
      try {
        // 记录搜索时 TMDB 认准的作品，结果卡片据此标注「对得上 / 同名其它」；
        // tmdb_id / kind 也随「下载选中」写进台账，后面「下载中 / 已下载资源」按它查入库
        const mk = metaPicker.current;
        state.searchedMeta = mk ? {
          title: mk.meta_title || '', year: mk.year || '', kind: mk.kind,
          is_anim: mk.is_anim, total_eps: mk.total_eps, tmdb_id: mk.tmdb_id || 0,
        } : null;
        const searchRules = effectiveRules(searchRuleCtl.collect());
        const r = await call('POST', 'search', {
          keyword: fKeyword.value.trim(), domains, preview: true,
          rules: Object.keys(searchRules).length ? searchRules : null,
        });
        if (!r.ok) { status.textContent = r.message || '搜索失败'; return; }
        state.result = r;
        state.selected.clear();
        state.onlyMatch = false;
        // 同站上次用的是什么规则（H.265 / 1080p / 中字）也说一句：排序就是按它走的
        status.textContent = `共 ${r.items.length} 条，符合规则 ${r.passed} 条`
          + (r.pref ? ` · 按上次规则优先：${r.pref}` : '');
        drawResults();
      } catch (e) {
        status.textContent = String(e && e.message ? e.message : e);
      } finally { btnSearch.disabled = false; }
    }, 'primary');
    btnSearch.append(iconEl('search', 15), el('span', '', '搜索资源'));

    actionBar.append(btnSearch);
    actionBar.append(button('下载选中', async () => {
      if (!state.result || !state.selected.size) { status.textContent = '请先勾选资源'; return; }
      const keys = Array.from(state.selected);
      const titles = {};
      const chosenItems = [];
      for (const item of state.result.items) {
        titles[item.key] = item.display_title || item.title;
        if (!state.selected.has(item.key)) continue;
        // 带上 attrs：下完插件就记住这个站用的编码/分辨率，下次同站优先；
        // 顺手把站点/集数/大小/规格/发布等也带上，已下载资源记录才详细
        chosenItems.push({
          key: item.key, domain: item.domain || '', site: item.site || '',
          attrs: item.attrs || {}, title: item.display_title || item.title || '',
          original_title: item.original_title || '',
          badges: item.badges || [],
          size_gb: item.size_gb, pubdate: item.pubdate || '',
          seeders: item.seeders, page_url: item.page_url || '',
          episode: item.episode, episodes: item.episodes || [],
          pack: !!item.pack, description: item.description || '',
        });
      }
      try {
        const r = await call('POST', 'download', {
          token: state.result.token, keys, titles, items: chosenItems,
          downloader: fDownloader.value, category: '',
          save_path: fSavePath.input.value.trim(),
          // 找资源页不绑订阅，带 TMDB 认准的片名和作品身份（tmdb_id / kind）下去：
          // 台账才能对账入库（没入库进「下载中」，入库后才进「已下载资源」永久保存）
          sub: (state.searchedMeta && state.searchedMeta.title) || fKeyword.value.trim() || '',
          show: (state.searchedMeta && state.searchedMeta.title) || fKeyword.value.trim() || '',
          tmdb_id: (state.searchedMeta && state.searchedMeta.tmdb_id) || 0,
          kind: (state.searchedMeta && state.searchedMeta.kind) || 'series',
          sub_id: '',
        });
        const ok = (r.results || []).filter((x) => x.ok).length;
        status.textContent = r.ok ? `已提交 ${ok}/${keys.length} 条` : (r.message || '提交失败');
        // 刚填的目录立刻进下拉（找资源页不会重载 options，这里手动补一条）
        const usedPath = fSavePath.input.value.trim();
        if (ok && usedPath && state.options) {
          const list = state.options.save_paths || (state.options.save_paths = []);
          if (!list.includes(usedPath)) list.unshift(usedPath);
          state.options.default_save_path = usedPath;
        }
        await reloadAll();
      } catch (e) { status.textContent = String(e && e.message ? e.message : e); }
    }, 'primary'));
    // 排序选择：默认按最新集数在前，一集一集往下排；符合规则 / 认准作品仍排最前。
    // 切换只重排当前结果，不重新搜站点。
    const sortSel = select([
      { value: 'ep_desc', label: '排序：最新集在前' },
      { value: 'ep_asc', label: '排序：最早集在前' },
      { value: 'date_desc', label: '排序：最新发布' },
      { value: 'seeders', label: '排序：做种最多' },
      { value: 'default', label: '排序：站点规则优先' },
    ], state.resultSort);
    sortSel.title = '只影响结果顺序：符合规则和认准作品的永远排最前；切换不用重新搜索。'
      + '旁边「栏优先」可把某个规格栏整栏提到最前，栏内顺序不变';
    sortSel.style.width = 'auto';
    sortSel.style.minWidth = '150px';
    sortSel.addEventListener('change', () => {
      state.resultSort = sortSel.value;
      drawResults();
    });
    actionBar.append(sortSel);
    // 分类栏排序：选哪个规格栏（4K·H.265 / 1080p·H.265 …），那一栏连同不符合规则的
    // 全部条目一起提到最前；栏内顺序、其余栏相对顺序、排序方式都不变。选项按当前结果实际存在的栏生成。
    const laneSel = select([{ value: '', label: '栏优先：符合规则在前' }], state.resultLane);
    laneSel.title = '选中的规格栏整栏置顶（含不符合规则的条目），栏内仍按原排序一集一集排';
    laneSel.style.width = 'auto';
    laneSel.style.minWidth = '160px';
    laneSel.addEventListener('change', () => {
      state.resultLane = laneSel.value;
      drawResults();
    });
    actionBar.append(laneSel);
    // 分类选择：默认按资源形态（整季包 / 分集第几集到第几集）→ 分辨率 → 编码分层；
    // 组里仍按「符合规则在前 + 所选排序」排，切换只重画，不重新搜站点。
    const groupSel = select([
      { value: 'spec', label: '分类：资源规格' },
      { value: 'match', label: '分类：作品匹配' },
      { value: 'none', label: '分类：不分组' },
    ], state.resultGroup);
    groupSel.title = '整季包 / 分集写明第几集到第几集，再分 1080p、4K，细到 H.265、H.264；组内排序不变';
    groupSel.style.width = 'auto';
    groupSel.style.minWidth = '140px';
    groupSel.addEventListener('change', () => {
      state.resultGroup = groupSel.value;
      drawResults();
    });
    actionBar.append(groupSel);
    actionBar.append(button('全选符合', () => {
      if (!state.result) return;
      for (const item of state.result.items) if (!item.reason) state.selected.add(item.key);
      drawResults();
    }));
    actionBar.append(button('清空选择', () => { state.selected.clear(); drawResults(); }));
    // 记错了规则（比如某站手滑下了 H.264）时一键回到「只看做种数」
    actionBar.append(button('忘记资源偏好', async () => {
      try {
        const r = await call('POST', 'pref/clear', {});
        status.textContent = r.ok ? '已清空资源偏好，之后按做种数排序' : (r.message || '清空失败');
      } catch (e) { status.textContent = String(e && e.message ? e.message : e); }
    }));
    actionBar.append(status);
    p.append(actionBar, resultBox);

    // 判断一条结果是否对得上搜索时 TMDB 认准的作品。
    // 返回 'ok'（标题里的确是这个作品）/ 'other'（含同名但其实是别的）/ null（没法判断）。
    // 「天下第一」后面直接跟中文（如「天下第一良配」）视为同名其它，不是认准那部。
    // 结果与「认准作品」的比对结论（片名/年份/剧影/集数/动画），一次算好给排序与卡片共用
    function metaMatchState(item) {
      return compareWork(item, state.searchedMeta);
    }

    function drawResults() {
      resultBox.innerHTML = '';
      if (!state.result) return;
      const msgs = (state.result.errors || []).map((e) => e.message).filter(Boolean);
      if (msgs.length) {
        const box = el('div', 'pts-banner');
        box.append(iconEl('alert', 15), el('div', '', msgs.join('\n')));
        resultBox.append(box);
      }
      if (!state.result.items.length) {
        resultBox.append(el('div', 'pts-empty', '没有搜到资源。可换个关键词，或确认 MP 站点已启用且有搜索索引。'));
        return;
      }
      // 一次算好每条的比对结论：片名 / 年份 / 剧影 / 集数 / 动画，排序与卡片共用
      const meta = state.searchedMeta;
      const cmpMap = new Map();
      const tally = { exact: 0, near: 0, other: 0, none: 0 };
      for (const it of state.result.items) {
        const c = compareWork(it, meta);
        cmpMap.set(it.key, c);
        tally[(c && c.level) || 'none'] += 1;
      }
      // 认准作品提示条：写明「按哪部、比了哪几个要素、这堆结果里有几条真对得上」
      if (meta && meta.title) {
        const bits = [];
        if (meta.year) bits.push(meta.year);
        if (meta.kind) bits.push(meta.kind === 'movie' ? '电影' : '剧集');
        if (typeof meta.is_anim === 'boolean') bits.push(meta.is_anim ? '动画' : '真人');
        if (meta.total_eps) bits.push('共 ' + meta.total_eps + ' 集');
        const line = el('div', 'pts-banner ' + (tally.exact ? 'info' : 'bad'));
        line.append(iconEl(tally.exact ? 'search' : 'alert', 15));
        const txt = el('div');
        txt.style.flex = '1';
        txt.style.minWidth = '0';
        const head = el('b', '', `按 TMDB 认准的《${meta.title}》搜索`);
        head.style.display = 'block';
        const want = el('span', '', bits.length ? `比对要素：${bits.join(' · ')}` : '');
        want.style.display = 'block';
        want.style.fontSize = '12px';
        want.style.opacity = '.8';
        const body = el('span', '');
        body.style.fontSize = '12px';
        body.style.opacity = '.85';
        if (tally.exact) {
          body.textContent = `这 ${state.result.items.length} 条里 ${tally.exact} 条对得上（片名、年份、类型、集号都核对过），已排最前`;
          if (tally.near || tally.other) body.textContent += `；${tally.near + tally.other} 条同名但要素不符或不是这部，标了原因`;
          body.textContent += '。';
        } else {
          body.textContent = `这 ${state.result.items.length} 条里没有一部是这部：`
            + `${tally.near} 条年份/类型/标称集数不符，${tally.other} 条是同名别的作品`
            + `${tally.none ? `，${tally.none} 条没提到这个名字` : ''}。别下错。`;
        }
        txt.append(head, want, body);
        line.append(txt);
        if (tally.exact) {
          const only = button(state.onlyMatch ? '显示全部' : `只看这部（${tally.exact}）`, () => {
            state.onlyMatch = !state.onlyMatch;
            drawResults();
          });
          only.className = 'pts-btn ghost';
          only.style.whiteSpace = 'nowrap';
          line.append(only);
        }
        resultBox.append(line);
      }
      // 排序：认准作品 → 符合规则（不变）→ 所选排序方式 → 原搜索顺序兜底。
      // 默认按集数倒序，最新一集在最前、一集一集往下排；同一集的多个版本挨在一起。
      const RANK = { exact: 0, none: 1, near: 2, other: 3 };
      const rankOf = (it) => {
        const c = cmpMap.get(it.key);
        return RANK[(c && c.level) || 'none'];
      };
      const sortMode = state.resultSort || 'ep_desc';
      const sortCmp = (a, b) => {
        if (sortMode === 'ep_desc') return epOf(b.it) - epOf(a.it);
        if (sortMode === 'ep_asc') {
          const ea = epOf(a.it) || Number.MAX_SAFE_INTEGER;
          const eb = epOf(b.it) || Number.MAX_SAFE_INTEGER;
          return ea - eb;
        }
        if (sortMode === 'date_desc') {
          return String((b.it.pubdate || '')).localeCompare(String((a.it.pubdate || '')));
        }
        if (sortMode === 'seeders') {
          return (Number(b.it.seeders) || 0) - (Number(a.it.seeders) || 0);
        }
        return 0; // default：保留站点规则/做种数排过的原始顺序
      };
      // 全集（整季包）永远单独在最前面，不受认准作品等级 / 符合规则 / 排序方式影响；
      // 其余仍是「认准作品 → 符合规则在前 → 所选排序（默认最新集在前）→ 原顺序」。
      let items = state.result.items
        .map((it, idx) => ({ it, idx }))
        .sort((a, b) => ((shapeOf(b.it) === 'pack' ? 1 : 0) - (shapeOf(a.it) === 'pack' ? 1 : 0))
          || (rankOf(a.it) - rankOf(b.it))
          || ((a.it.reason ? 1 : 0) - (b.it.reason ? 1 : 0))
          || sortCmp(a, b)
          || (a.idx - b.idx))
        .map((x) => x.it);
      if (state.onlyMatch && tally.exact) items = items.filter((it) => rankOf(it) === 0);
      const grid = el('div', 'pts-grid');
      const groupMode = state.resultGroup || 'spec';
      const addCard = (item) => grid.append(resultCard(item, cmpMap.get(item.key)));
      // 「栏优先」下拉只列当前结果里真实存在的规格栏，按编码→分辨率→色调类型排；
      // 切换分组或重新搜索后，失效的选中值自动回到默认。
      const refreshLaneOptions = (lanes) => {
        const opts = [{ value: '', label: '栏优先：符合规则在前' }];
        for (const lane of lanes) {
          opts.push({ value: lane.key,
            label: `栏优先：${lane.res} · ${lane.codec} · ${lane.tone}` });
        }
        if (state.resultLane && !opts.some((o) => o.value === state.resultLane)) state.resultLane = '';
        laneSel.innerHTML = '';
        for (const o of opts) {
          const node = el('option', '', o.label);
          node.value = o.value;
          if (o.value === state.resultLane) node.selected = true;
          laneSel.append(node);
        }
        laneSel.disabled = groupMode !== 'spec' || !lanes.length;
      };
      {
        const seen = new Set(), lanes = [];
        for (const it of items) {
          if (shapeOf(it) !== 'ep') continue;
          const s = specOf(it);
          const tone = toneOf(it);
          const key = s.codec + '|' + s.res + '|' + tone;
          if (seen.has(key)) continue;
          seen.add(key);
          lanes.push({ key, codec: s.codec, res: s.res, tone });
        }
        lanes.sort((a, b) => (CODEC_ORDER.indexOf(a.codec) - CODEC_ORDER.indexOf(b.codec))
          || (RES_ORDER.indexOf(a.res) - RES_ORDER.indexOf(b.res))
          || (TONE_ORDER.indexOf(a.tone) - TONE_ORDER.indexOf(b.tone)));
        refreshLaneOptions(lanes);
      }
      // 分组头带「全选本栏」：勾上把这一栏（含不符合规则的）整栏加进下载选择，取消则整栏移除。
      const addHead = (text, cls, rows) => {
        const node = el('div', 'pts-group' + (cls ? ' ' + cls : ''));
        if (!rows || !rows.length) { node.textContent = text; grid.append(node); return node; }
        node.append(el('span', '', text));
        const keys = rows.map((it) => it.key);
        const picked = keys.filter((k) => state.selected.has(k)).length;
        const label = el('label', 'pts-lane-all');
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = picked === keys.length;
        cb.indeterminate = picked > 0 && picked < keys.length;
        cb.title = `全选本栏 ${keys.length} 条（含不符合规则的）`;
        cb.addEventListener('change', () => {
          for (const k of keys) cb.checked ? state.selected.add(k) : state.selected.delete(k);
          drawResults();
        });
        label.append(cb, el('span', '', picked
          ? `全选本栏（已选 ${picked}/${keys.length}）` : `全选本栏（${keys.length}）`));
        node.append(label);
        grid.append(node);
        return node;
      };
      if (groupMode === 'none') {
        // 只排序不分组：回到一整片按集数一集一集排的列表
        for (const item of items) addCard(item);
      } else if (groupMode === 'match') {
        // 旧分类：按「是不是认准的那部作品」分四组
        const buckets = [[], [], [], []];
        for (const it of items) buckets[rankOf(it)].push(it);
        const titles = [
          '✓ 匹配认准作品',
          '其它结果',
          '同名但年份 / 类型 / 标称集数不符（不是这部）',
          '同名其它作品（片名被别的剧名包着）',
        ];
        const showHeads = !!(meta && meta.title) && !state.onlyMatch
          && buckets.filter((b) => b.length).length > 1;
        buckets.forEach((bucket, idx) => {
          if (!bucket.length) return;
          if (showHeads) addHead(`${titles[idx]} · ${bucket.length} 条`, idx === 0 ? 'ok' : 'dim', bucket);
          for (const item of bucket) addCard(item);
        });
      } else {
        // 默认分类：全集（整季包）单独一类在最上面，下面按「分辨率 + 编码 + 色调类型」
        // 一栏一栏显示（4K·H.265·SDR / 4K·H.265·杜比视界 / 1080p·H.265·HDR …）。
        // 分桶只归类、不二次排序，栏内沿用上面全局排好的顺序：
        // 符合规则在前 → 所选排序（默认最新集在前 40-39-38）→ 认准作品 → 原顺序。
        const packs = [], singles = [], others = [];
        for (const it of items) {
          const shape = shapeOf(it);
          if (shape === 'pack') packs.push(it);
          else if (shape === 'ep') singles.push(it);
          else others.push(it);
        }
        if (packs.length) {
          // 全集栏内也按「符合规则在前 → 最新集在前」排，和分集栏口径一致
          const orderedPacks = packs
            .map((it, idx) => ({ it, idx }))
            .sort((a, b) => ((a.it.reason ? 1 : 0) - (b.it.reason ? 1 : 0))
              || sortCmp(a, b)
              || (rankOf(a.it) - rankOf(b.it))
              || (a.idx - b.idx))
            .map((x) => x.it);
          addHead(`全集 · ${epRange(orderedPacks) || '整季包'} · ${orderedPacks.length} 条`,
            'ok', orderedPacks);
          for (const item of orderedPacks) addCard(item);
        }
        // 规格栏按「编码 → 分辨率 → 色调类型」组合，栏里写明分集第几集到第几集。
        // 1080p 与 4K 一样按 SDR / HDR / HDR 60fps / 杜比视界 / 单 X 细分。
        const lanes = new Map();
        for (const it of singles) {
          const s = specOf(it);
          const tone = toneOf(it);
          const k = s.codec + '|' + s.res + '|' + tone;
          if (!lanes.has(k)) lanes.set(k, { codec: s.codec, res: s.res, tone, rows: [] });
          lanes.get(k).rows.push(it);
        }
        const laneList = Array.from(lanes.values());
        // 选了「栏优先」就整栏置顶（含不符合规则的条目），其余仍是
        // 有符合规则的栏排前面、纯不符合规则的栏沉到最下面；栏内顺序一律不动。
        const firstLane = state.resultLane || '';
        laneList.sort((a, b) => {
          const ak = a.codec + '|' + a.res + '|' + a.tone;
          const bk = b.codec + '|' + b.res + '|' + b.tone;
          const af = firstLane && ak === firstLane ? 0 : 2;
          const bf = firstLane && bk === firstLane ? 0 : 2;
          const ap = af + (a.rows.some((it) => !it.reason) ? 0 : 1);
          const bp = bf + (b.rows.some((it) => !it.reason) ? 0 : 1);
          return (ap - bp)
            || (CODEC_ORDER.indexOf(a.codec) - CODEC_ORDER.indexOf(b.codec))
            || (RES_ORDER.indexOf(a.res) - RES_ORDER.indexOf(b.res))
            || (TONE_ORDER.indexOf(a.tone) - TONE_ORDER.indexOf(b.tone));
        });
        for (const lane of laneList) {
          // 栏内严格按「符合规则在前 → 所选排序（默认集数倒序 40-39-38）」重排，
          // 不让「认准作品等级」插到集数前面打乱一集一集的顺序
          const ordered = lane.rows
            .map((it, idx) => ({ it, idx }))
            .sort((a, b) => ((a.it.reason ? 1 : 0) - (b.it.reason ? 1 : 0))
              || sortCmp(a, b)
              || (rankOf(a.it) - rankOf(b.it))
              || (a.idx - b.idx))
            .map((x) => x.it);
          const range = epRange(ordered);
          addHead(`${lane.res} · ${lane.codec} · ${lane.tone}${range ? ' · 分集 ' + range : ''}`
            + ` · ${ordered.length} 条`, 'sub', ordered);
          for (const item of ordered) addCard(item);
        }
        if (others.length) {
          addHead(`其它结果 · ${others.length} 条`, 'dim', others);
          for (const item of others) addCard(item);
        }
      }
      resultBox.append(grid);
    }

    function resultCard(item, cmp) {
      const c = el('div', 'pts-card main');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = state.selected.has(item.key);
      // 规则不符的也允许勾：手动挑资源时照样能下，只是红字写明原因、
      // 且排在同一栏的后面 / 不符合规格的栏沉到最下面。
      cb.addEventListener('change', () => cb.checked
        ? state.selected.add(item.key) : state.selected.delete(item.key));
      const main = el('div', 'pts-main');
      main.append(el('div', 'pts-title', item.display_title || item.title || '（无标题）'));
      if (item.display_subtitle) main.append(el('div', 'pts-sub', item.display_subtitle));
      if (item.original_title) main.append(el('div', 'pts-sub', '原名：' + item.original_title));
      const badges = el('div', 'pts-badges');
      // 比对结论放在最前，一眼看清「是不是这部」，后面才是站点标签与规则结论
      const mb = matchBadge(cmp === undefined ? metaMatchState(item) : cmp);
      if (mb) badges.append(el('span', 'pts-badge ' + mb.cls, mb.text));
      // 集数标签：按集数排序时一眼看出排到哪集了，整季包写覆盖范围
      const epNo = epOf(item);
      if (epNo) {
        const eps = item.episodes;
        const epText = (item.pack && Array.isArray(eps) && eps.length > 1)
          ? `整季包（${Math.min.apply(null, eps.map(Number))}~${epNo} 集）`
          : `第 ${epNo} 集`;
        badges.append(el('span', 'pts-badge', epText));
      }
      // 色调类型徽章：和分类栏用的是同一套判定，方便核对这条归到哪一栏
      const tone = toneOf(item);
      const labelSet = (item.badges || []).map((b) => String(b));
      if (tone && tone !== '未标注类型' && !labelSet.includes(tone)) {
        badges.append(el('span', 'pts-badge tone', tone));
      }
      for (const b of item.badges || []) badges.append(el('span', 'pts-badge', b));
      if (item.reason) badges.append(el('span', 'pts-badge warn', item.reason));
      else badges.append(el('span', 'pts-badge ok', '符合规则'));
      main.append(badges);
      const meta = el('div', 'pts-meta');
      meta.append(el('span', '', item.site || ''), el('span', '', fmtSize(item.size_gb)),
        el('span', '', '做种 ' + (item.seeders ?? '—')),
        el('span', '', '完成 ' + (item.grabs ?? '—')),
        el('span', '', item.pubdate || ''));
      main.append(meta);
      if (item.page_url) {
        const a = el('a', 'pts-sub', '详情页');
        a.href = item.page_url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.style.color = 'var(--acc)';
        main.append(a);
      }
      c.append(cb, main);
      return c;
    }
  }

  // -------------------------------------------------------------- 运行记录
  // 记录页的筛选用模块级变量记住，刷新数据后不会跳回「全部」
  let logFilter = 'hits';
  let logFilterTouched = false;
  const logOpen = new Set();
  function shortTime(s) {
    const t = String(s || '');
    const m = t.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
    if (!m) return t;
    const now = new Date();
    const ymd = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
    const hm = `${m[4]}:${m[5]}`;
    if (`${m[1]}-${m[2]}-${m[3]}` === ymd) return '今天 ' + hm;
    if (m[1] === String(now.getFullYear())) return `${m[2]}-${m[3]} ${hm}`;
    return `${m[1]}-${m[2]}-${m[3]} ${hm}`;
  }
  function statusBadge(l) {
    const st = String(l.status || '');
    if (st === 'ok') return el('span', 'pts-badge ok', '成功');
    if (st === 'waiting') return el('span', 'pts-badge mid', '等待更新');
    if (st === 'error') return el('span', 'pts-badge warn', '出错');
    if (st === 'fixing') return el('span', 'pts-badge mid', '自动重整');
    if (st === 'inflight') return el('span', 'pts-badge mid', '待入库');
    if (st === 'skip') return el('span', 'pts-badge', '未到更新日');
    return el('span', 'pts-badge', st || '—');
  }
  function hitCell(l) {
    const found = Number(l.found || 0);
    const sent = Number(l.submitted || 0);
    const box = el('span', 'pts-lg-num' + (sent ? '' : ' zero'));
    box.append(el('b', '', sent + ' 条'), el('span', '', ` · 命中 ${found}`));
    box.title = `提交 ${sent} 条到下载器，本轮搜索命中 ${found} 条`;
    return box;
  }

  // ---- 已下载资源：按剧名归组，一行一部剧；点开看集数 1、2、3… 和每条种子的详细规格 ----
  const hitOpen = new Set();
  const HIT_GENERIC_SUB = ['手动下载', '远程直下', '订阅先手'];

  function hitShowOf(h) {
    const show = String((h && h.show) || '').trim();
    if (show) return show;
    const sub = String((h && h.sub) || '').trim();
    if (sub && !HIT_GENERIC_SUB.includes(sub)) return sub;
    const t = String((h && h.title) || '').trim();
    if (!t) return '未命名';
    const clean = t.replace(/\s*(?:第\s*\d+(?:\s*[-~～至]\s*\d+)?\s*[集话話]|S\d{1,2}E\d{1,4}|EP?\s*\d{1,4})(?![0-9]).*$/i, '').trim();
    return clean || t;
  }

  function hitEpsOf(h) {
    const out = [];
    if (h && Array.isArray(h.episodes)) {
      for (const x of h.episodes) {
        const n = Number(x);
        if (Number.isFinite(n) && n > 0) out.push(n);
      }
    }
    if (!out.length && h && h.episode !== undefined && h.episode !== null && h.episode !== '') {
      const n = Number(h.episode);
      if (Number.isFinite(n) && n > 0) out.push(n);
    }
    if (!out.length && h) {
      const hay = [h.title, h.original_title].filter(Boolean).join(' ');
      const m = hay.match(/[sS]\d{1,2}[eE](\d{1,4})/) || hay.match(/第\s*(\d{1,4})\s*[集话話]/);
      if (m) {
        const n = parseInt(m[1], 10);
        if (Number.isFinite(n) && n > 0) out.push(n);
      }
    }
    return Array.from(new Set(out)).sort((a, b) => a - b);
  }

  // v1.10.119：已下载资源只认「下载完成并刮削入库确认过」（landed_eps / 电影 landed），
  // 永久保存；还没入库的提交（还在下 / 已下完等待整理）单独在「下载中」栏显示。
  function hitLandedEpsOf(h) {
    const out = [];
    if (h && Array.isArray(h.landed_eps)) {
      for (const x of h.landed_eps) {
        const n = Number(x);
        if (Number.isFinite(n) && n > 0) out.push(n);
      }
    }
    return Array.from(new Set(out)).sort((a, b) => a - b);
  }

  function hitIsLanded(h) {
    if (!h) return false;
    if (h.landed === true) return true;
    return hitLandedEpsOf(h).length > 0;
  }

  function hitEpText(h) {
    const eps = hitEpsOf(h);
    if (eps.length > 1) {
      const contiguous = eps.every((n, i) => i === 0 || n === eps[i - 1] + 1);
      if (contiguous) return `第 ${eps[0]}~${eps[eps.length - 1]} 集（${eps.length} 集）`;
      // 有缺号就逐个列出（第 1~3、5 集），别只写首尾把漏掉的集藏起来
      return `第 ${epSeqText(eps)} 集（${eps.length} 集）`;
    }
    if (eps.length === 1) return `第 ${eps[0]} 集`;
    return h && h.pack ? '整季包' : '';
  }

  function hitResText(h) {
    if (h && h.resolution) return String(h.resolution);
    const sp = specOf(h || {});
    return sp.res && sp.res !== '其它规格' ? sp.res : '';
  }

  function hitSizeText(h) {
    const g = Number(h && h.size_gb);
    if (!Number.isFinite(g) || g <= 0) return '';
    if (g >= 1) return (Math.round(g * 100) / 100).toString().replace(/\.0+$/, '') + ' GB';
    return Math.max(1, Math.round(g * 1024)) + ' MB';
  }

  // v1.10.129：实时做种 / 下载人数（下载器任务里的 num_seeds / num_leechs），读不到返回 ''
  function hitSeedPeerText(h) {
    const has = (v) => v !== undefined && v !== null && v !== '';
    const sRaw = has(h && h.live_seeders) ? h.live_seeders : (has(h && h.seeders) ? h.seeders : null);
    const pRaw = has(h && h.live_leechers) ? h.live_leechers : (has(h && h.peers) ? h.peers : null);
    const bits = [];
    const s = Number(sRaw);
    const p = Number(pRaw);
    if (sRaw !== null && Number.isFinite(s) && s >= 0) bits.push('做种 ' + Math.round(s));
    if (pRaw !== null && Number.isFinite(p) && p >= 0) bits.push('下载 ' + Math.round(p));
    return bits.join(' · ');
  }

  function hitSpecText(h) {
    const bits = [];
    const push = (v) => {
      const s = String(v || '').trim();
      if (s && !bits.includes(s)) bits.push(s);
    };
    if (h && h.spec) {
      for (const part of String(h.spec).split(' · ')) push(part);
    } else {
      const sp = specOf(h || {});
      if (h && h.resolution) push(h.resolution);
      else if (sp.res && sp.res !== '其它规格') push(sp.res);
      if (sp.codec && sp.codec !== '其它编码') push(sp.codec);
    }
    const tone = toneOf(h || {});
    if (tone && !/^(单 |未标注)/.test(tone)) push(tone);
    for (const b of ((h && h.badges) || [])) {
      const s = String(b || '').trim();
      if (!s || /^(FREE|H&R|免费)$/i.test(s)) continue;
      push(s);
    }
    return bits.join(' · ');
  }

  function renderHitsModule(p) {
    // 已下载资源只放「下载完成并刮削入库确认过」的记录：永久保存（观影后删了也不重复下）。
    // 提交了但还没入库的（还在下 / 已下完等待整理）都在「下载中」栏，不混进这里。
    const hits = (state.hits || []).filter(hitIsLanded);
    const selfDone = state.selfaddDone || [];
    if (!hits.length && !selfDone.length) {
      p.append(el('div', 'pts-empty', '还没有已入库的已下载资源。下载完成并刮削入库后会自动记在这里，永久保存——观影后删了也不会重复下载；正在下载的去「下载中」看。'));
      return;
    }
    if (!hits.length) {
      // 只有自添已入库：直接渲染下面的「自添种子 · 入库完毕」区块
    }
    const groups = new Map();
    for (const h of hits) {
      const key = hitShowOf(h);
      if (!groups.has(key)) {
        groups.set(key, { key, name: key, hits: [], landedEps: new Set(),
                          landedRows: 0, sites: new Set(), res: new Set() });
      }
      const g = groups.get(key);
      g.hits.push(h);
      const eps = hitLandedEpsOf(h);
      for (const e of eps) g.landedEps.add(e);
      g.landedRows += 1;
      if (h.site) g.sites.add(String(h.site));
      const r = hitResText(h);
      if (r) g.res.add(r);
    }
    const list = el('div', 'pts-hit-list');
    if (hits.length) for (const g of groups.values()) {
      const open = hitOpen.has(g.key);
      const box = el('div', 'pts-hit' + (open ? ' open' : ''));
      const landedEps = Array.from(g.landedEps).sort((a, b) => a - b);
      const latestAt = g.hits.reduce((at, h) => (h && h.at && String(h.at) > String(at || '') ? h.at : at), '');
      // 展开后的明细按集号升序排（1、2、3、4…）：按提交时间倒序找漏了哪集很费劲；
      // 同集多条再按提交时间排，整季包（没有单集号）排在最后。
      g.hits.sort((a, b) => {
        const ea = hitEpsOf(a)[0], eb = hitEpsOf(b)[0];
        const ka = ea === undefined ? Number.MAX_SAFE_INTEGER : ea;
        const kb = eb === undefined ? Number.MAX_SAFE_INTEGER : eb;
        if (ka !== kb) return ka - kb;
        return String(a && a.at || '').localeCompare(String(b && b.at || ''));
      });
      const row = el('div', 'pts-hit-row');
      row.setAttribute('role', 'button');
      row.tabIndex = 0;
      row.title = open ? '点击收起已下载集数与每条资源的详细记录' : '点击展开已下载集数与每条资源的详细记录';
      const badges = [];
      if (landedEps.length) {
        badges.push(el('span', 'pts-badge ok', `已下载 ${landedEps.length} 集`));
      } else {
        badges.push(el('span', 'pts-badge ok', `已下载 ${g.landedRows} 条`));
      }
      row.append(el('span', 'pts-hit-caret', '▶'),
        el('b', 'pts-hit-name', g.name),
        ...badges,
        el('span', 'pts-hit-meta', `共 ${g.hits.length} 条记录 · 已入库永久保留`));
      if (g.sites.size) row.append(el('span', 'pts-hit-meta', '站点：' + Array.from(g.sites).join(' / ')));
      if (g.res.size) row.append(el('span', 'pts-hit-meta', '分辨率：' + Array.from(g.res).join(' / ')));
      if (latestAt) row.append(el('span', 'pts-hit-meta', '最近 ' + shortTime(latestAt)));
      const flip = () => {
        if (hitOpen.has(g.key)) hitOpen.delete(g.key); else hitOpen.add(g.key);
        renderLogs();
      };
      row.addEventListener('click', flip);
      row.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); }
      });
      box.append(row);
      if (open) {
        const body = el('div', 'pts-hit-body');
        const epWrap = el('div', 'pts-hit-eps');
        if (landedEps.length) {
          epWrap.append(el('span', 'pts-muted', '已入库集数（按集号升序，永久算已下载）：'));
          for (const n of landedEps) {
            const chip = el('span', 'pts-hit-ep', String(n));
            chip.title = `第 ${n} 集 · 已入库`;
            epWrap.append(chip);
          }
          const gap = epGapText(landedEps);
          if (gap) epWrap.append(el('span', 'pts-muted', gap));
        } else {
          epWrap.append(el('span', 'pts-muted', '已入库：'));
          for (const h of g.hits) epWrap.append(el('span', 'pts-hit-ep', h.pack ? '全集' : '正片'));
        }
        body.append(epWrap);
        // 明细卡片流式排版：窄屏下不再被 8 列表格挤成「一个字符一行」
        const items = el('div', 'pts-hit-items');
        for (const h of g.hits) {
          const item = el('div', 'pts-hit-item');
          const line = el('div', 'pts-log-line');
          const tAt = el('span', 'pts-lg-time', shortTime(h.at));
          tAt.title = h.at || '';
          line.append(tAt);
          const epText = hitEpText(h);
          if (epText) line.append(el('span', 'pts-log-chip', epText));
          const resText = hitResText(h);
          if (resText) line.append(el('span', 'pts-hit-meta', resText));
          if (h.site || h.domain) line.append(el('span', 'pts-hit-meta', h.site || h.domain));
          const sizeText = hitSizeText(h);
          if (sizeText) line.append(el('span', 'pts-hit-meta', sizeText));
          if (h.downloader) line.append(el('span', 'pts-hit-meta', h.downloader));
          if (h.auto_deleted_at) {
            const gone = el('span', 'pts-hit-meta', '已自动删除 ' + shortTime(h.auto_deleted_at));
            gone.title = '下载满 ' + (h.auto_delete_hours || 48)
              + ' 小时后自动删除了下载器种子任务和视频文件（永久台账保留，不会重新下载）';
            line.append(gone);
          }
          item.append(line);
          const tTitle = el('span', 'pts-hit-item-title', h.title || '');
          const tips = [h.title || ''];
          if (h.original_title && h.original_title !== h.title) tips.push(h.original_title);
          if (h.pubdate) tips.push('种子发布：' + h.pubdate);
          if (h.description) tips.push(h.description);
          if (h.page_url) tips.push(h.page_url);
          tTitle.title = tips.filter(Boolean).join('\n');
          item.append(tTitle);
          const specText = hitSpecText(h);
          if (specText) item.append(el('span', 'pts-hit-item-spec', specText));
          items.append(item);
        }
        body.append(items);
        box.append(body);
      }
      list.append(box);
    }
    if (hits.length) p.append(list);
    // v1.10.152：自添种子整理入库完成 → 显示「入库完毕」（已从待入库移除，不再重复通知）
    if (selfDone.length) {
      const doneHead = el('div', 'pts-sec-h');
      doneHead.append(el('h4', '', '自添种子 · 入库完毕'));
      p.append(doneHead);
      p.append(el('div', 'pts-sec-desc',
        '你自己往下载器加的自添种子，整理入库完成后记在这里并显示「入库完毕」；已从待入库移除，不再发 QQ 确认 / 提醒。'));
      const doneList = el('div', 'pts-hit-list');
      for (const d of selfDone) {
        const box = el('div', 'pts-hit');
        const row = el('div', 'pts-hit-row static');
        row.append(el('span', 'pts-badge ok', '入库完毕'),
          el('b', 'pts-hit-name', d.name || d.title || d.hash || '自添种子'),
          el('span', 'pts-log-chip', '自添'));
        if (d.downloader) row.append(el('span', 'pts-hit-meta', d.downloader));
        if (d.done_at || d.at) row.append(el('span', 'pts-hit-meta', shortTime(d.done_at || d.at)));
        row.title = '自添种子已整理入库完毕，不再出现在待入库、不再重复通知';
        box.append(row);
        doneList.append(box);
      }
      p.append(doneList);
    }
  }

  // ---- 下载中：读下载器实时状态（真正还在下的种子），已下完的挪「待入库」，入库后自动进「已下载资源」 ----
  // v1.10.130：按来源分栏（订阅 / 收资源 / 自添）+ 只留真正下载中的种子。
  let dlSourceFilter = 'all';   // all / 订阅 / 收资源 / 自添
  // v1.10.132：待入库「全选 + 批量手动刮削入库」——记录被勾选的待入库卡片 key
  let dlIngestSel = new Set();
  let dlIngestAll = false;      // 全选开关（全选后新刷新仍保持全选）

  // 一张「下载中 / 待入库」卡片：head 徽标 + 标题 + 来源 chip + 做种/下载人数 + 主体 + 手动按钮 + 进度条
  function dlIngestKey(h) {
    return String(h.dedup_key || h.hash || h.path || '');
  }
  function renderDlCard(h, opts) {
    opts = opts || {};
    const st = String(h.live_state || 'unknown');
    const progRaw = Number(h.live_progress);
    const prog = (h.live_progress === null || h.live_progress === undefined || !Number.isFinite(progRaw))
      ? null : Math.max(0, Math.min(100, progRaw));
    const box = el('div', 'pts-hit');
    const head = el('div', 'pts-hit-row static');
    let badge;
    if (st === 'downloading') {
      badge = el('span', 'pts-badge mid', prog !== null ? `下载中 ${prog}%` : '下载中');
      badge.title = '下载器实时状态：种子还在下载中，进度取自下载器';
    } else if (st === 'ready') {
      badge = el('span', 'pts-badge ok', '已下完 · 等待刮削入库');
      badge.title = '下载器里已经下完（做种 / 等待整理），刮削入库确认后自动进「已下载资源」永久保存';
    } else {
      badge = el('span', 'pts-badge', '待确认');
      badge.title = '下载器没返回这个种子的进度（查不了 / 没记 hash / 状态未知）；入库后会自动进「已下载资源」';
    }
    head.append(badge, el('b', 'pts-hit-name', hitShowOf(h)));
    // v1.10.132：待入库勾选框（批量手动刮削入库用）——加在标题右侧，仅待入库场景显示
    if (opts.selectable) {
      const k = dlIngestKey(h);
      const cbox = document.createElement('input');
      cbox.type = 'checkbox';
      cbox.style.marginRight = '10px';
      cbox.style.cursor = 'pointer';
      cbox.style.transform = 'scale(1.15)';
      cbox.title = '勾选后可从待入库顶部「手动刮削入库」一起入库';
      // v1.10.137：行勾选只由 dlIngestSel 驱动，不再被 dlIngestAll 强制勾上——
      // 否则全选开着时单行永远取消不掉，用户「想只刮 1 个」实际全刮。
      cbox.checked = dlIngestSel.has(k);
      cbox.addEventListener('change', () => {
        if (cbox.checked) dlIngestSel.add(k);
        else {
          dlIngestSel.delete(k);
          // 取消单行 → 全选状态同步解除（不再强制所有行勾选）
          dlIngestAll = false;
        }
        renderLogs();
      });
      head.append(cbox);
    }
    // v1.10.128：来源分类（订阅 / 收资源 / 自添）——自添是用户直接往下载器加的种子
    if (h.source) {
      const srcChip = el('span', 'pts-log-chip', h.source);
      srcChip.title = h.source === '自添'
        ? '用户自己往下载器加的种子（不在插件台账）：同样盯是否刮削入库，入库完毕为完结；自添只记录有没有入库，通过 QQ 互通通知'
        : '来源：' + h.source;
      head.append(srcChip);
    }
    const epText = hitEpText(h);
    if (epText) head.append(el('span', 'pts-log-chip', epText));
    const resText = hitResText(h);
    if (resText) head.append(el('span', 'pts-hit-meta', resText));
    if (h.site || h.domain) head.append(el('span', 'pts-hit-meta', h.site || h.domain));
    const sizeText = hitSizeText(h);
    if (sizeText) head.append(el('span', 'pts-hit-meta', sizeText));
    // v1.10.129：实时做种 / 下载人数（随下载器状态每 5 秒刷新）
    const seedPeerText = hitSeedPeerText(h);
    if (seedPeerText) head.append(el('span', 'pts-hit-meta', seedPeerText));
    if (h.downloader) head.append(el('span', 'pts-hit-meta', h.downloader));
    if (h.at) head.append(el('span', 'pts-hit-meta', shortTime(h.at)));
    box.append(head);
    const body = el('div', 'pts-hit-body');
    body.style.display = 'block';
    const tTitle = el('span', 'pts-hit-item-title', h.title || '');
    const tips = [h.title || ''];
    if (h.original_title && h.original_title !== h.title) tips.push(h.original_title);
    if (h.page_url) tips.push(h.page_url);
    tTitle.title = tips.filter(Boolean).join('\n');
    body.append(tTitle);
    const specText = hitSpecText(h);
    if (specText) body.append(el('span', 'pts-hit-item-spec', specText));
    // v1.10.124：自动触发失败的原因留个痕（老记录 / 下载器报错时知道卡在哪）
    if (h.ingest_state === 'failed' && h.ingest_msg) {
      const failNote = el('div', 'pts-hit-meta', '自动触发未成功：' + h.ingest_msg);
      failNote.style.marginTop = '6px';
      body.append(failNote);
    }
    // v1.10.125/129：已触发刮削入库、还在等入库——让用户知道系统在干活
    if (h.ingest_state === 'triggered') {
      const okNote = el('div', 'pts-hit-meta',
        '正在刮削入库…' + (Number(h.ingest_tries) > 0 ? `（第 ${h.ingest_tries} 次）` : ''));
      okNote.style.marginTop = '6px';
      body.append(okNote);
    }
    // v1.10.152：已确认过刮削入库——等整理跑完自动入库并从待入库移除
    if (h.ingest_state === 'confirmed') {
      const cNote = el('div', 'pts-hit-meta', '已确认刮削入库，正在等整理完成…');
      cNote.style.marginTop = '6px';
      body.append(cNote);
    }
    // v1.10.133：卡片级独立「手动刮削入库」按钮已移除，统一走待入库顶部
    // 「手动刮削入库（选中 N）」一条（勾选单个种子再点即可）——避免一条变两条。
    const pct = st === 'ready' ? 100 : prog;
    if (pct !== null) {
      const bar = el('div', 'pts-dl-prog');
      const fill = el('span');
      fill.style.width = pct + '%';
      bar.append(fill);
      body.append(bar);
    }
    box.append(body);
    return box;
  }

  // 按来源过滤行（all / 订阅 / 收资源 / 自添）
  function dlRowsBySource(rows) {
    if (dlSourceFilter === 'all') return rows;
    return rows.filter((r) => (r.source || '') === dlSourceFilter);
  }

  // 来源分栏（订阅 / 收资源 / 自添）+ 渲染行列表
  // v1.10.152：待入库（opts.hideAll）不显示「全部」——只按分类直接显示，默认选第一个有数据的分类
  function renderDlSubTabs(p, rows, emptyText, opts) {
    opts = opts || {};
    const all = rows.length;
    const sub = rows.filter((r) => (r.source || '') === '订阅').length;
    const collect = rows.filter((r) => (r.source || '') === '收资源').length;
    const selfadd = rows.filter((r) => (r.source || '') === '自添').length;
    const tabs = [];
    if (!opts.hideAll) tabs.push({ value: 'all', label: `全部 ${all}` });
    tabs.push({ value: '订阅', label: `订阅 ${sub}` });
    tabs.push({ value: '收资源', label: `收资源 ${collect}` });
    tabs.push({ value: '自添', label: `自添 ${selfadd}` });
    if (opts.hideAll && dlSourceFilter === 'all') {
      const first = [['订阅', sub], ['收资源', collect], ['自添', selfadd]].find(([, n]) => n > 0);
      dlSourceFilter = first ? first[0] : '订阅';
    }
    const seg = segmented(tabs, dlSourceFilter, () => { dlSourceFilter = seg.get(); renderLogs(); });
    const sbar = el('div', 'pts-lgbar');
    sbar.append(seg.node);
    p.append(sbar);
    const shown = dlRowsBySource(rows);
    if (!shown.length) {
      p.append(el('div', 'pts-empty', rows.length
        ? (opts.hideAll
          ? '这个分类下没有待入库的记录，换其它分类看看。'
          : `这个来源下没有记录，换「全部」或其它来源看看。`)
        : emptyText));
      return;
    }
    const list = el('div', 'pts-hit-list');
    for (const h of shown) list.append(renderDlCard(h, { selectable: !!opts.selectable }));
    p.append(list);
  }

  // 「下载中」：只留真正还在下的种子（stage=downloading），按来源分栏
  function renderDownloadingModule(p) {
    const rows = (state.downloading || []).filter((r) => r.stage === 'downloading');
    if (!rows.length) {
      p.append(el('div', 'pts-empty', '当前没有正在下载的种子。提交下载后这里实时读下载器状态：还在下显示进度；'
        + '下完的种子自动进「待入库」，刮削入库后进「已下载资源」。进度与做种 / 下载人数每 5 秒自动刷新。'));
      return;
    }
    const hint = el('div', 'pts-sec-desc',
      '这里只显示下载器里**还在下**的种子（下载中）：按来源分栏——订阅（插件订阅下载的）/ 收资源（收资源添加的下载）'
      + ' / 自添（你自己往下载器加的）。已下完的种子不在这里，自动挪到「待入库」。'
      + '行内实时显示做种 / 下载人数（群内总数，来自下载器 tracker），每 5 秒自动刷新。');
    p.append(hint);
    renderDlSubTabs(p, rows, '当前没有正在下载的种子。');
  }

  // 「待入库」：已下完（做种 / 等待整理）还没刮削入库 + 状态待确认的种子
  // v1.10.132：只显示新鲜（30 天内提交）的，老种子不进待入库也不再刮削；
  // 顶部加「全选 + 手动刮削入库（选中 N）」批量，单种子仍可单独点。
  function renderIngestModule(p) {
    const rows = (state.downloading || []).filter((r) => r.stage === 'ingest');
    if (!rows.length) {
      dlIngestSel.clear();
      dlIngestAll = false;
      p.append(el('div', 'pts-empty', '当前没有待入库的种子。已下完的种子会在这里等刮削入库：'
        + '订阅 / 收资源下完 2 分钟自动刮削入库（不用问，失败自动重试）；'
        + '自添种子才发 QQ 互通确认，回「确认入库」/「全部整理」才按解析身份入库；'
        + '整理入库完成的会及时移出这里，不再重复通知。'));
      return;
    }
    // v1.10.137：自愈——勾选集合里已不在待入库的 key（入库了 / 被过滤了）清掉，
    // 全选状态只在这些行真被全选时才保持，避免残留状态导致「单选刮全部」。
    const rowKeys = new Set(rows.map((r) => dlIngestKey(r)));
    for (const k of Array.from(dlIngestSel)) {
      if (!rowKeys.has(k)) dlIngestSel.delete(k);
    }
    dlIngestAll = dlIngestAll && dlIngestSel.size === rowKeys.size;
    const hint = el('div', 'pts-sec-desc',
      '已下完（做种 / 等待整理）但还没刮削入库的种子在这里等。订阅 / 收资源下完 2 分钟还没识别到入库，会自动刮削入库'
      + '（不用问，失败自动重试）；自添种子（你自己往下载器加的）才发 QQ 互通确认。'
      + '整理入库完成的会及时移出待入库（自添记「入库完毕」，不再重复通知，只有没入库的才提醒）。'
      + '等不及可以勾选后点上方「手动刮削入库」立刻触发。本版更新安装日之前的老记录不再显示、也不再刮削。');
    p.append(hint);
    // 顶部工具栏：全选 + 批量手动刮削入库（合并成一条，卡片级按钮已移除）
    const bar = el('div', 'pts-bar');
    bar.style.marginTop = '10px';
    bar.style.gap = '10px';
    const selAll = document.createElement('input');
    selAll.type = 'checkbox';
    selAll.style.cursor = 'pointer';
    selAll.style.transform = 'scale(1.15)';
    selAll.checked = dlIngestAll;
    selAll.title = '全选当前「待入库」里的种子（含各来源）';
    selAll.addEventListener('change', () => {
      dlIngestAll = selAll.checked;
      if (dlIngestAll) {
        for (const r of rows) dlIngestSel.add(dlIngestKey(r));
      } else {
        dlIngestSel.clear();
      }
      renderLogs();
    });
    const selLabel = el('span', '', '全选');
    selLabel.style.cursor = 'pointer';
    selLabel.addEventListener('click', () => { selAll.checked = !selAll.checked; selAll.dispatchEvent(new Event('change')); });
    const selCount = rows.length;
    const batchBtn = button(`手动刮削入库（选中 ${dlIngestSel.size}）`, async () => {
      if (batchBtn.disabled) return;
      // 勾选为空时提示先选
      if (!dlIngestSel.size) {
        alert('请先勾选要入库的种子（点卡片标题右侧的勾选框，或用「全选」）。');
        return;
      }
      batchBtn.disabled = true;
      batchBtn.textContent = '正在触发…';
      try {
        const items = [];
        for (const r of rows) {
          if (dlIngestSel.has(dlIngestKey(r))) {
            items.push({ key: dlIngestKey(r), hash: r.hash || '' });
          }
        }
        const r = await call('POST', 'ingest/batch', { items });
        alert(r.ok ? (r.message || '已触发刮削入库') : ('没触发成功：' + (r.message || '未知错误')));
        dlIngestSel.clear();
        dlIngestAll = false;
        await refreshLogsQuiet(true);
      } catch (e) {
        const raw = String(e && e.message ? e.message : e);
        const msg = /\b404\b/.test(raw)
          ? '插件后端还没加载「批量刮削入库」接口：刚升级的话去 MoviePilot 插件页重载一次本插件，再刷新本页重试'
          : raw;
        alert('触发失败：' + msg);
      } finally {
        batchBtn.disabled = false;
        batchBtn.textContent = `手动刮削入库（选中 ${dlIngestSel.size}）`;
      }
    }, 'primary');
    batchBtn.title = '对勾选的待入库种子批量触发刮削入库（用户已明确意图，直接按身份入库）；单个种子勾选它再点这里即可';
    batchBtn.style.whiteSpace = 'nowrap';
    bar.append(selAll, selLabel, batchBtn,
      el('span', 'pts-muted', `共 ${selCount} 条待入库`));
    p.append(bar);
    // v1.10.152：待入库不显示「全部」，只按分类直接显示（订阅 / 收资源 / 自添）
    renderDlSubTabs(p, rows, '当前没有待入库的种子。', { selectable: true, hideAll: true });
  }

  // v1.10.88 固定设置独立标签页：新建订阅默认用的常用站点 / 默认自带 / 资源规则。
  function renderDefs() {
    const p = panels.defs;
    if (!p) return;
    p.innerHTML = '';
    if (!state.options) return;
    const def = state.options.defaults || {};
    const card = el('div', 'pts-sec');
    const h = el('div', 'pts-sec-h');
    h.append(el('h4', '', '固定设置（新建订阅默认）'),
      el('span', 'pts-muted', '提前设好常用站点、默认自带与规则，以后新增订阅自动带出'));
    card.append(h);
    card.append(el('div', 'pts-sec-desc',
      '分两层：先勾「常用站点」（订阅编辑和「找资源」里默认展开、排在前面，没勾的收进「非常用站点」折叠）；再在常用站点里勾「默认自带」——只有默认自带的站点会在新建订阅 / 找资源时自动勾上，常用但没勾默认自带只是展示方便，不强制带出。资源规则同理，已有订阅不会被改动，需要例外时在那个订阅里单独改即可。'));
    const defFavSet = new Set((def.fav_site_ids || def.site_ids || []).map(String));
    const defDefSet = new Set((def.site_ids || []).map(String));
    const defPicker = sitePicker(state.options.sites || [], defFavSet, null,
      Array.from(defFavSet), { mode: 'fix', defaultSites: defDefSet });
    const defPf = el('div', 'pts-f');
    defPf.append(el('span', '', '常用站点（默认展开）· 常用站点里再勾「默认自带」'), defPicker.node);
    card.append(defPf);
    const defRuleH = el('div', 'pts-sec-h');
    defRuleH.append(el('h4', '', '默认资源规则'));
    card.append(defRuleH);
    const defRuleCtl = ruleControls(state.options.rule_options || {}, def.rules || {}, null);
    card.append(defRuleCtl.node);
    // v1.10.151：关注下载器——下载中 / 待入库 只看勾选的下载器，自动刮削入库也只针对它
    // v1.10.153：一个都不勾 = 不关注任何下载器（不读取下载器任务、不显示任何种子）
    const defWatchH = el('div', 'pts-sec-h');
    defWatchH.style.marginTop = '18px';
    defWatchH.append(el('h4', '', '关注下载器'));
    card.append(defWatchH);
    card.append(el('div', 'pts-sec-desc',
      '勾哪个下载器就只关注哪个：「下载中」「待入库」只显示这个下载器里的种子，自动刮削入库也只针对它（不是所有下载器都关注，也不是所有下完的都刮削推送）。一个都不勾 = 不关注任何下载器：不读取下载器里的任务，下载中 / 原先已下载完成的种子都不显示；只有插件记录过「下载中」的种子，下完才会进待入库（自添也一样，没被插件记录过的不进待入库）。'));
    const defDls = state.options.downloaders || [];
    const defWatchSet = new Set((def.watch_downloaders || []).map(String));
    const defWatchToggles = [];
    const defWatchRow = el('div', 'pts-bar');
    defWatchRow.style.flexWrap = 'wrap';
    defWatchRow.style.gap = '14px';
    if (!defDls.length) defWatchRow.append(el('span', 'pts-muted', '没读到下载器（检查 MP 下载器设置）'));
    defDls.forEach((d) => {
      const dn = String(d.name || d.id || '');
      const tg = toggle(`${dn}${d.type ? '（' + d.type + '）' : ''}`, defWatchSet.has(dn), null);
      defWatchToggles.push({ name: dn, tg });
      defWatchRow.append(tg.node);
    });
    card.append(defWatchRow);
    // v1.10.122：下载满 N 小时自动删除种子任务和视频文件（全局开关，默认关闭 / 默认 48 小时）
    const defAutoH = el('div', 'pts-sec-h');
    defAutoH.style.marginTop = '18px';
    defAutoH.append(el('h4', '', '下载满时长自动删除（全局）'));
    card.append(defAutoH);
    card.append(el('div', 'pts-sec-desc',
      '默认关闭、默认 48 小时，可自己填。开启后：不管订阅、找资源还是 QQ 收资源，有没有单开「到点自动删除」，全部按下载时间起算，下载满设定小时数后自动删除下载器里的种子任务和视频文件（含已整理入库的同名视频文件）。「已下载资源」永久台账会保留（标「已自动删除」），看后删了也不会重复下载。'));
    const defAutoToggle = toggle('全局自动删除（默认关闭）', !!def.auto_delete, null);
    defAutoToggle.node.title = '打开后全部订阅 / 找资源 / QQ 收资源都按下载时间自动删除；关着时只有订阅里单开了「到点自动删除」的才删';
    const defAutoHours = textInput(def.auto_delete_hours || 48, 'number', '48');
    defAutoHours.min = '1';
    defAutoHours.max = '8760';
    defAutoHours.style.width = '96px';
    defAutoHours.title = '下载满多少小时后自动删除，默认 48，可填 1 ~ 8760';
    const defAutoRow = el('div', 'pts-bar');
    defAutoRow.style.marginTop = '10px';
    defAutoRow.style.gap = '10px';
    defAutoRow.append(defAutoToggle.node, el('span', '', '下载满'), defAutoHours, el('span', '', '小时后自动删除种子和视频文件'));
    card.append(defAutoRow);
    const defBar = el('div', 'pts-bar');
    const defStatus = el('span', 'pts-muted', '');
    const btnDef = button('保存固定设置', async () => {
      btnDef.disabled = true;
      const rawHours = Number(String(defAutoHours.value).trim());
      if (!Number.isFinite(rawHours) || rawHours < 1 || rawHours > 8760) {
        defStatus.textContent = '自动删除小时数需为 1 ~ 8760 的整数';
        btnDef.disabled = false;
        return;
      }
      defStatus.textContent = '保存中…';
      try {
        const r = await call('POST', 'defaults', {
          // 常用站点 = 分栏里勾的；默认自带 = 常用站点里再勾「默认自带」的
          fav_site_ids: defPicker.get(),
          site_ids: defPicker.getDefaults(),
          rules: effectiveRules(defRuleCtl.collect()),
          auto_delete: defAutoToggle.get(),
          auto_delete_hours: Math.round(rawHours),
          watch_downloaders: defWatchToggles.filter((x) => x.tg.get()).map((x) => x.name),
        });
        defStatus.textContent = r.ok ? (r.message || '已保存') : (r.message || '保存失败');
        if (r.ok && r.defaults && state.options) state.options.defaults = r.defaults;
        if (r.ok) refreshLogsQuiet(true);
      } catch (e) {
        defStatus.textContent = String(e && e.message ? e.message : e);
      } finally { btnDef.disabled = false; }
    }, 'primary');
    defBar.append(btnDef, defStatus);
    card.append(defBar);
    p.append(card);
  }

  function renderLogs() {
    const p = panels.logs;
    p.innerHTML = '';
    if (!state.options) return;
    const bar = el('div', 'pts-bar');
    const btn = button('', async () => {
      btn.disabled = true;
      try { await reloadAll(); } finally { btn.disabled = false; }
    });
    btn.append(iconEl('refresh', 15), el('span', '', '刷新'));
    const btnNotify = button('', async () => {
      btnNotify.disabled = true;
      try {
        const r = await call('POST', 'notify/test', {});
        alert((r.ok ? '已发送测试通知。\n' : '发送失败：') + (r.message || ''));
      } catch (e) {
        alert('发送失败：' + String(e && e.message ? e.message : e));
      } finally {
        btnNotify.disabled = false;
      }
    });
    btnNotify.title = '按 MP 设置 → 通知 里配的渠道（QQ / 微信 / TG 等）发一条测试消息';
    btnNotify.append(iconEl('bell', 15), el('span', '', '测试通知'));
    const btnSample = button('', async () => {
      btnSample.disabled = true;
      try {
        const r = await call('POST', 'notify/test', { kind: 'import' });
        alert((r.ok ? '已发送「已入库」示例通知。\n' : '发送失败：') + (r.message || ''));
      } catch (e) {
        alert('发送失败：' + String(e && e.message ? e.message : e));
      } finally {
        btnSample.disabled = false;
      }
    });
    btnSample.title = '按真实「已入库」通知格式推一条示例（用订阅里的真实片名/集数拼，不改数据、不记台账）';
    btnSample.append(iconEl('bell', 15), el('span', '', '入库刮削推送'));
    // 「入库刮削推送」主开关：默认关（订阅+非订阅都关），用户自己开。
    // 开启后 MP 刮削完成进媒体库就实时推送；插件订阅的带「订阅推送｜」，非订阅的不带。
    const libToggle = toggle('自动入库推送', !!((state.options || {}).notify_library_push), async () => {
      try {
        const r = await call('POST', 'notify/import-toggle', { enabled: libToggle.get() });
        if (!r.ok) {
          libToggle.set(!libToggle.get());
          alert('设置失败：' + (r.message || ''));
        } else {
          if (state.options) state.options.notify_library_push = !!r.enabled;
        }
      } catch (e) {
        libToggle.set(!libToggle.get());
        alert('设置失败：' + String(e && e.message ? e.message : e));
      }
    });
    libToggle.node.title = '「入库刮削推送」总开关，默认关闭：刮削完成进媒体库就实时推一条「已入库」（插件订阅的标题带「订阅推送｜」，非订阅的不带）；关着就一律不推';
    const selfDoneRows = state.selfaddDone || [];
    const hitLandedCount = (state.hits || []).filter(hitIsLanded).length + selfDoneRows.length;
    const dlRows = state.downloading || [];
    // v1.10.130：下载中只留真正在下的（stage=downloading），已下完 / 待确认挪「待入库」
    const dlLive = dlRows.filter((r) => r.stage === 'downloading').length;
    const dlIngest = dlRows.filter((r) => r.stage === 'ingest').length;
    bar.append(btn, btnNotify, btnSample, libToggle.node, el('span', 'pts-muted',
      `运行记录 ${state.logs.length} 条 · 下载中 ${dlLive} 条 · 待入库 ${dlIngest} 条 · 已下载 ${hitLandedCount} 条`));
    p.append(bar);

    // 顶上按模块分：下载中 / 待入库 / 已下载资源单独分栏（和「有下载」分开）；其余是执行记录筛选，
    // 执行记录只留最近 N 天，超时自动清掉；下载中与已下载资源由下载器状态 / 台账给出。
    const logs = state.logs || [];
    const nHit = logs.filter((l) => Number(l.submitted || 0) > 0).length;
    const nErr = logs.filter((l) => l.status === 'error').length;
    if (!logFilterTouched && logFilter === 'hits' && !hitLandedCount && dlRows.length) {
      logFilter = 'downloading';   // 刚提交下载还没入库：默认先看「下载中」
    }
    const seg = segmented([
      { value: 'downloading', label: `下载中 ${dlLive}` },
      { value: 'ingest', label: `待入库 ${dlIngest}` },
      { value: 'hits', label: `已下载资源 ${hitLandedCount}` },
      { value: 'all', label: `全部 ${logs.length}` },
      { value: 'hit', label: `有下载 ${nHit}` },
      { value: 'err', label: `出错 ${nErr}` },
    ], logFilter, () => { logFilter = seg.get(); logFilterTouched = true; renderLogs(); });
    const lgbar = el('div', 'pts-lgbar');
    lgbar.append(seg.node);
    p.append(lgbar);

    if (logFilter === 'downloading') {
      const dTitle = sectionTitle('下载中');
      dTitle.append(el('span', 'pts-muted', '只显示下载器里还在下的种子，按来源分栏；已下完的自动挪「待入库」'));
      p.append(dTitle);
      renderDownloadingModule(p);
      return;
    }

    if (logFilter === 'ingest') {
      const iTitle = sectionTitle('待入库');
      iTitle.append(el('span', 'pts-muted', '已下完（做种 / 等待整理）还没刮削入库的种子：订阅 / 收资源下完 2 分钟自动刮削入库，自添才发 QQ 互通确认'));
      p.append(iTitle);
      renderIngestModule(p);
      return;
    }

    if (logFilter === 'hits') {
      const hTitle = sectionTitle('已下载资源');
      hTitle.append(el('span', 'pts-muted', '下载完成并入库确认过的永久记录（观影后删了也不重复下载）；按剧名一行一部，点开看集数和详细记录'));
      p.append(hTitle);
      renderHitsModule(p);
      return;
    }

    const lgTitle = sectionTitle('执行记录');
    lgTitle.append(el('span', 'pts-muted',
      `只保留最近 ${state.logDays || 3} 天，超时自动清理；已下载资源单独保存`));
    p.append(lgTitle);
    const shown = logs.filter((l) => {
      if (logFilter === 'hit') return Number(l.submitted || 0) > 0;
      if (logFilter === 'err') return l.status === 'error';
      return true;
    }).slice(0, 60);
    if (!shown.length) {
      p.append(el('div', 'pts-empty', logs.length
        ? '这个筛选下没有记录，换「全部」看看。'
        : '最近没有执行记录。创建订阅并启用后，到点执行会在这里留痕。'));
    } else {
      p.append(renderLogGroups(shown));
    }
  }

  // 执行记录按订阅归组：一行一个订阅（像文件夹），点开看该订阅每次执行的卡片；
  // 窄屏（手机）下不再被多列表格挤成「一行一个字」。
  function renderLogGroups(shown) {
    const groups = new Map();
    for (const l of shown) {
      const key = String(l.sub_id || l.sub || '—');
      const name = String(l.sub || '—');
      if (!groups.has(key)) groups.set(key, { key, name, items: [] });
      groups.get(key).items.push(l);
    }
    const list = el('div', 'pts-log-list');
    for (const g of groups.values()) {
      const open = logOpen.has(g.key);
      const latest = g.items[0] || {};
      const sent = g.items.reduce((n, x) => n + Number(x.submitted || 0), 0);
      const box = el('div', 'pts-log' + (open ? ' open' : ''));
      const row = el('div', 'pts-log-row');
      row.setAttribute('role', 'button');
      row.tabIndex = 0;
      row.title = open ? '点击收起该订阅的执行记录' : '点击展开该订阅每次执行的详情';
      row.append(el('span', 'pts-hit-caret', '▶'),
        el('b', 'pts-hit-name', g.name),
        statusBadge(latest),
        el('span', 'pts-hit-meta', shortTime(latest.at)));
      if (latest.target) row.append(el('span', 'pts-hit-meta', latest.target));
      row.append(el('span', 'pts-hit-meta',
        `${g.items.length} 条` + (sent ? ` · 已提交 ${sent} 条` : '')));
      const flip = () => {
        if (logOpen.has(g.key)) logOpen.delete(g.key); else logOpen.add(g.key);
        renderLogs();
      };
      row.addEventListener('click', flip);
      row.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); }
      });
      box.append(row);
      if (open) {
        const body = el('div', 'pts-log-body');
        for (const l of g.items) {
          const item = el('div', 'pts-log-item');
          const line = el('div', 'pts-log-line');
          const tAt = el('span', 'pts-lg-time', shortTime(l.at));
          tAt.title = l.at || '';
          line.append(tAt, statusBadge(l));
          if (l.note) line.append(el('span', 'pts-log-chip', l.note));
          if (l.target) line.append(el('span', 'pts-hit-meta', l.target));
          if (l.resolution) line.append(el('span', 'pts-hit-meta', l.resolution));
          if (l.site) line.append(el('span', 'pts-hit-meta', l.site));
          line.append(hitCell(l));
          item.append(line);
          const msg = el('span', 'pts-lg-msg', l.message || l.status || '');
          if (l.message) msg.title = l.message;
          item.append(msg);
          body.append(item);
        }
        box.append(body);
      }
      list.append(box);
    }
    return list;
  }

  function table(headers, rows) {
    const wrap = el('div', 'pts-tablewrap');
    const t = el('table', 'pts-table');
    const thead = el('thead');
    const htr = el('tr');
    for (const h of headers) htr.append(el('th', '', h));
    thead.append(htr);
    t.append(thead);
    const tbody = el('tbody');
    for (const row of rows) {
      const tr = el('tr');
      for (const v of row) {
        const td = el('td');
        // 单元格允许直接放节点（状态徽标、带样式的数字），文本仍按原样写
        if (v instanceof Node) td.append(v);
        else td.textContent = (v === null || v === undefined) ? '' : String(v);
        tr.append(td);
      }
      tbody.append(tr);
    }
    t.append(tbody);
    wrap.append(t);
    return wrap;
  }

  boot();
  return selfDispose;
}

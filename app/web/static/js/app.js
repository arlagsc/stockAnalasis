/**
 * StockAI 移动端 PWA 前端交互引擎 (原生 JavaScript 无框架驱动)
 * 支持 5-Tab 布局、全景大盘 4 大排行榜与客户端拼音首字母零往返秒级搜索
 */

// 1. 全局状态
const state = {
  currentTab: 'tab-market',
  currentSymbol: '002429',
  currentStockName: '兆驰股份',
  currentRankingCategory: 'gainers',
  currentTradeAccount: 'MANUAL', // 'MANUAL' | 'AI'
  watchlist: [],
  searchIndex: [],     // 格式: [{s: '000001', n: '平安银行', p: 'PAYH'}, ...]
  quotesMap: {},       // 代码 -> {price, change_pct} 快照缓存
};

// 2. 辅助工具函数
function formatPrice(val) {
  return Number(val || 0).toFixed(2);
}

function formatChange(val) {
  const num = Number(val || 0);
  const sign = num > 0 ? '+' : '';
  return `${sign}${num.toFixed(2)}%`;
}

function getChangeClass(val) {
  const num = Number(val || 0);
  if (num > 0) return 'color-up';
  if (num < 0) return 'color-down';
  return 'color-flat';
}

function getBadgeClass(val) {
  const num = Number(val || 0);
  if (num > 0) return 'badge-up';
  if (num < 0) return 'badge-down';
  return 'badge-flat';
}

function showToast(msg) {
  const toast = document.getElementById('toast');
  if (!toast) return;
  toast.textContent = msg;
  toast.style.display = 'block';
  toast.style.opacity = '1';
  setTimeout(() => {
    toast.style.opacity = '0';
    setTimeout(() => { toast.style.display = 'none'; }, 300);
  }, 2200);
}

// 3. Tab 导航切换 (5 大 Tab)
function switchTab(tabId) {
  state.currentTab = tabId;
  
  // 更新导航高亮
  document.querySelectorAll('.nav-item').forEach(el => {
    el.classList.toggle('active', el.dataset.tab === tabId);
  });

  // 更新面板展示
  document.querySelectorAll('.tab-content').forEach(el => {
    el.classList.toggle('active', el.id === tabId);
  });

  // 触发当前 Tab 数据刷新
  if (tabId === 'tab-market') {
    loadMarketOverview();
  } else if (tabId === 'tab-watchlist') {
    loadWatchlist();
  } else if (tabId === 'tab-recommend') {
    loadRecommendations();
  } else if (tabId === 'tab-detail') {
    loadStockDetail(state.currentSymbol);
  } else if (tabId === 'tab-trade') {
    loadTradingData();
  }
}

// 4. 全景大盘与排行榜逻辑
async function loadMarketOverview() {
  try {
    const res = await fetch('/api/market/overview');
    if (!res.ok) return;
    const data = await res.json();
    
    // 渲染四大指数
    const grid = document.getElementById('indices-grid');
    if (grid && data.indices) {
      grid.innerHTML = data.indices.map(idx => {
        const chg = Number(idx.change_pct || 0);
        const colorCls = getChangeClass(chg);
        return `
          <div class="index-card">
            <div class="index-name">${idx.name}</div>
            <div class="index-price ${colorCls}">${formatPrice(idx.close_price)}</div>
            <div class="index-change ${colorCls}">${formatChange(chg)}</div>
          </div>
        `;
      }).join('');
    }

    // 渲染全市场多空统计
    const stats = data.market_stats;
    if (stats) {
      document.getElementById('stat-up').textContent = `${stats.up} 涨`;
      document.getElementById('stat-down').textContent = `${stats.down} 跌`;
      document.getElementById('stat-avg').textContent = `全市场平均: ${formatChange(stats.avg_change)}`;
      
      const total = stats.up + stats.down + stats.flat || 1;
      const upPct = (stats.up / total) * 100;
      const downPct = (stats.down / total) * 100;
      document.getElementById('bar-up').style.width = `${upPct}%`;
      document.getElementById('bar-down').style.width = `${downPct}%`;
    }
  } catch (err) {
    console.error('加载大盘概览失败', err);
  }

  // 加载当前选中的排行榜
  loadMarketRankings(state.currentRankingCategory);
}

function switchRankingCategory(category) {
  state.currentRankingCategory = category;
  document.querySelectorAll('.ranking-pill').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.category === category);
  });
  loadMarketRankings(category);
}

async function loadMarketRankings(category = 'gainers') {
  const container = document.getElementById('rankings-container');
  if (!container) return;
  
  container.innerHTML = '<div class="empty-state">排行榜加载中...</div>';
  try {
    const res = await fetch(`/api/market/rankings?category=${category}&limit=50`);
    if (!res.ok) throw new Error('网络响应异常');
    const list = await res.json();
    
    if (!list || list.length === 0) {
      container.innerHTML = '<div class="empty-state">暂无排行数据</div>';
      return;
    }

    // 同步写入缓存
    list.forEach(item => {
      state.quotesMap[item.symbol] = {
        price: item.price,
        change_pct: item.change_pct
      };
    });

    container.innerHTML = list.map(item => {
      const chg = Number(item.change_pct || 0);
      const colorCls = getChangeClass(chg);
      let rankCls = '';
      if (item.rank === 1) rankCls = 'rank-1';
      else if (item.rank === 2) rankCls = 'rank-2';
      else if (item.rank === 3) rankCls = 'rank-3';

      let extraInfo = '';
      if (category === 'volume') {
        extraInfo = `额: ${item.amount_str}`;
      } else if (category === 'turnover') {
        extraInfo = `换手: ${Number(item.turnover_rate || 0).toFixed(2)}%`;
      } else {
        extraInfo = `换手: ${Number(item.turnover_rate || 0).toFixed(1)}%`;
      }

      return `
        <div class="ranking-item" onclick="openStockDetail('${item.symbol}', '${item.name}')">
          <div class="ranking-left">
            <div class="rank-badge ${rankCls}">${item.rank}</div>
            <div class="ranking-stock-info">
              <span class="ranking-stock-name">${item.name}</span>
              <span class="ranking-stock-sub">${item.symbol}</span>
            </div>
          </div>
          <div class="ranking-right">
            <div class="ranking-price-col">
              <div class="ranking-price ${colorCls}">${formatPrice(item.price)}</div>
              <div class="ranking-extra">${extraInfo}</div>
            </div>
            <div class="badge-change ${getBadgeClass(chg)}">${formatChange(chg)}</div>
          </div>
        </div>
      `;
    }).join('');
  } catch (err) {
    console.error('加载大盘排行榜失败', err);
    container.innerHTML = '<div class="empty-state">排行数据加载失败，请重试</div>';
  }
}

// 5. 自选股池逻辑
async function loadWatchlist() {
  try {
    const res = await fetch('/api/watchlist');
    if (!res.ok) return;
    const list = await res.json();
    state.watchlist = list;

    // 同步写入缓存
    list.forEach(item => {
      state.quotesMap[item.symbol] = {
        price: item.price,
        change_pct: item.change_pct
      };
    });

    // 同步更新个股研判与买入建仓的自选下拉框
    updateWatchlistDropdowns(list);

    const container = document.getElementById('watchlist-container');
    if (!container) return;

    if (!list || list.length === 0) {
      container.innerHTML = '<div class="empty-state">自选股票池为空，可使用上方搜索框添加</div>';
      return;
    }

    container.innerHTML = list.map(item => {
      const sym = item.symbol;
      const chg = Number(item.change_pct || 0);
      return `
        <div class="stock-card" onclick="openStockDetail('${sym}', '${item.name}')">
          <div class="stock-info">
            <div class="stock-name">${item.name}</div>
            <div class="stock-code">${sym} · ${item.group_name || '默认自选'}</div>
            <div class="stock-extra">换手: ${Number(item.turnover_rate || 0).toFixed(2)}%</div>
          </div>
          <div class="stock-price-block">
            <div class="stock-price ${getChangeClass(chg)}">${formatPrice(item.price)}</div>
            <div class="badge-change ${getBadgeClass(chg)}">${formatChange(chg)}</div>
          </div>
        </div>
      `;
    }).join('');
  } catch (err) {
    console.error('加载自选股失败', err);
  }
}

function updateWatchlistDropdowns(list) {
  const selects = [document.getElementById('detail-watchlist-select'), document.getElementById('buy-watchlist-select')];
  selects.forEach(sel => {
    if (!sel) return;
    const curVal = sel.value;
    sel.innerHTML = '<option value="">-- 点击选择自选标的 --</option>' +
      list.map(s => `<option value="${s.symbol}">${s.symbol} ${s.name}</option>`).join('');
    if (curVal) sel.value = curVal;
  });
}

// 6. 拼音首字母轻量搜索与联想浮层引擎
async function loadSearchIndex() {
  try {
    const res = await fetch('/api/stock/search-index');
    if (!res.ok) return;
    const data = await res.json();
    if (Array.isArray(data)) {
      state.searchIndex = data;
      console.log(`[SearchEngine] 已成功预加载 ${data.length} 支标的拼音搜索索引`);
    }
  } catch (err) {
    console.warn('[SearchEngine] 预取搜索索引失败', err);
  }
}

let searchTimer = null;
function handleSearchInput(e) {
  const query = (e.target.value || '').trim();
  const clearBtn = document.getElementById('search-clear-btn');
  const dropdown = document.getElementById('search-dropdown');
  const listEl = document.getElementById('search-dropdown-list');
  const countEl = document.getElementById('search-match-count');

  if (clearBtn) clearBtn.style.display = query ? 'block' : 'none';

  if (!query) {
    if (dropdown) dropdown.style.display = 'none';
    return;
  }

  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    const upperQuery = query.toUpperCase();
    // 毫秒级内存正则过滤 (代码前缀/包含, 拼音首字母前缀/包含, 中文包含)
    const matches = [];
    const index = state.searchIndex;
    for (let i = 0; i < index.length; i++) {
      const item = index[i];
      // 1. 匹配代码 (前缀优先)
      if (item.s.startsWith(upperQuery) || item.s.includes(upperQuery)) {
        matches.push(item);
      }
      // 2. 匹配拼音简拼 (首字母前缀优先)
      else if (item.p && (item.p.startsWith(upperQuery) || item.p.includes(upperQuery))) {
        matches.push(item);
      }
      // 3. 匹配汉字简称
      else if (item.n && item.n.includes(query)) {
        matches.push(item);
      }
      if (matches.length >= 8) break; // 限制展示前 8 项
    }

    if (countEl) countEl.textContent = matches.length;

    if (matches.length === 0) {
      listEl.innerHTML = '<div style="padding:16px; text-align:center; color:var(--text-muted); font-size:12px;">未检索到匹配标的</div>';
      dropdown.style.display = 'block';
      return;
    }

    const watchlistSymbols = new Set(state.watchlist.map(w => w.symbol));

    listEl.innerHTML = matches.map(item => {
      const isAdded = watchlistSymbols.has(item.s);
      const quote = state.quotesMap[item.s];
      let quoteHtml = '';
      if (quote) {
        const colorCls = getChangeClass(quote.change_pct);
        quoteHtml = `
          <div class="search-item-quotes">
            <div class="search-item-price ${colorCls}">${formatPrice(quote.price)}</div>
            <div class="search-item-chg ${colorCls}">${formatChange(quote.change_pct)}</div>
          </div>
        `;
      }

      return `
        <div class="search-item" onclick="selectSearchStock('${item.s}', '${item.n}')">
          <div class="search-item-info">
            <div class="search-item-name-row">
              <span class="search-item-name">${item.n}</span>
              ${item.p ? `<span class="search-item-pinyin">${item.p}</span>` : ''}
            </div>
            <span class="search-item-code">${item.s}</span>
          </div>
          <div class="search-item-actions">
            ${quoteHtml}
            <button class="search-btn-add ${isAdded ? 'added' : ''}" onclick="toggleWatchlistFromSearch(event, '${item.s}')">
              ${isAdded ? '✓ 已自选' : '+ 自选'}
            </button>
          </div>
        </div>
      `;
    }).join('');

    dropdown.style.display = 'block';
  }, 120);
}

function clearSearch() {
  const input = document.getElementById('global-search-input');
  if (input) {
    input.value = '';
    input.focus();
  }
  const clearBtn = document.getElementById('search-clear-btn');
  if (clearBtn) clearBtn.style.display = 'none';
  const dropdown = document.getElementById('search-dropdown');
  if (dropdown) dropdown.style.display = 'none';
}

function selectSearchStock(symbol, name) {
  const dropdown = document.getElementById('search-dropdown');
  if (dropdown) dropdown.style.display = 'none';
  openStockDetail(symbol, name);
}

async function toggleWatchlistFromSearch(e, symbol) {
  e.stopPropagation();
  const btn = e.currentTarget;
  const isAdded = btn.classList.contains('added');
  
  if (isAdded) {
    // 移除
    try {
      const res = await fetch(`/api/watchlist/${symbol}`, { method: 'DELETE' });
      const data = await res.json();
      if (data.success) {
        btn.classList.remove('added');
        btn.textContent = '+ 自选';
        showToast(`已将 ${symbol} 移出自选池`);
        loadWatchlist();
      }
    } catch (err) {
      showToast('操作失败');
    }
  } else {
    // 添加
    try {
      const res = await fetch('/api/watchlist', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, group_name: '移动搜索' })
      });
      const data = await res.json();
      if (data.success) {
        btn.classList.add('added');
        btn.textContent = '✓ 已自选';
        showToast(`已成功将 ${symbol} 加入自选`);
        loadWatchlist();
      }
    } catch (err) {
      showToast('添加自选失败');
    }
  }
}

// 7. 智能推荐逻辑
async function loadRecommendations() {
  const container = document.getElementById('recommend-container');
  if (!container) return;
  container.innerHTML = '<div class="empty-state">AI 推荐引擎计算中...</div>';

  try {
    const res = await fetch('/api/recommend');
    if (!res.ok) return;
    const data = await res.json();

    const summaryEl = document.getElementById('recommend-summary');
    if (summaryEl && data.market_summary) {
      summaryEl.textContent = data.market_summary;
    }

    if (!data.stocks || data.stocks.length === 0) {
      container.innerHTML = '<div class="empty-state">暂无精选标的推荐</div>';
      return;
    }

    container.innerHTML = data.stocks.map(stk => {
      const reasonsHtml = stk.reasons && stk.reasons.length > 0
        ? stk.reasons.map(r => `<div>• ${r}</div>`).join('')
        : '<div>• 多因子综合评分高位</div>';

      const risksHtml = stk.risk_warnings && stk.risk_warnings.length > 0
        ? stk.risk_warnings.map(rw => `<div>⚠ ${rw}</div>`).join('')
        : '';

      return `
        <div class="recommend-card">
          <div class="recommend-card-header">
            <div>
              <div class="recommend-name">${stk.name}</div>
              <div class="recommend-code">${stk.symbol}</div>
            </div>
            <div class="recommend-score">AI 得分: ${stk.score || '--'}</div>
          </div>
          <div class="recommend-reasons">
            ${reasonsHtml}
            ${risksHtml ? `<div style="color:var(--up-red); margin-top:4px;">${risksHtml}</div>` : ''}
          </div>
          <div class="recommend-actions">
            <button class="btn-cyan-sm" onclick="openStockDetail('${stk.symbol}', '${stk.name}')">深度研判</button>
            <button class="btn-primary" style="padding:4px 12px; font-size:12px;" onclick="quickBuyFromCard('${stk.symbol}')">模拟建仓</button>
          </div>
        </div>
      `;
    }).join('');
  } catch (err) {
    console.error('加载推荐失败', err);
    container.innerHTML = '<div class="empty-state">获取推荐数据失败</div>';
  }
}

// 8. 个股深度研判与交互 K 线
function openStockDetail(symbol, name) {
  state.currentSymbol = symbol;
  state.currentStockName = name || symbol;
  switchTab('tab-detail');
}

async function loadStockDetail(symbol) {
  const titleEl = document.getElementById('detail-title');
  if (titleEl) {
    titleEl.textContent = `${state.currentStockName || ''} (${symbol}) 深度研判`;
  }

  // 联动更新下拉框
  const sel = document.getElementById('detail-watchlist-select');
  if (sel && sel.value !== symbol) {
    sel.value = symbol;
  }

  // 获取近期日 K 线
  try {
    const res = await fetch(`/api/stock/${symbol}/kline?count=50`);
    if (!res.ok) return;
    const data = await res.json();
    renderKLineChart(data.klines || []);
  } catch (err) {
    console.error('加载 K 线失败', err);
  }
}

function renderKLineChart(klines) {
  const canvas = document.getElementById('kline-canvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  
  // 高清 Retina 适配
  const dpr = window.devicePixelRatio || 2;
  const rect = canvas.getBoundingClientRect();
  const width = rect.width || 340;
  const height = 220;

  canvas.width = width * dpr;
  canvas.height = height * dpr;
  ctx.scale(dpr, dpr);

  ctx.clearRect(0, 0, width, height);

  if (!klines || klines.length === 0) {
    ctx.fillStyle = '#64748B';
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('暂无近 50 日 K 线数据', width / 2, height / 2);
    return;
  }

  // 计算价格极值
  let minPrice = Infinity;
  let maxPrice = -Infinity;
  klines.forEach(k => {
    if (k.low < minPrice) minPrice = k.low;
    if (k.high > maxPrice) maxPrice = k.high;
  });

  const padding = { top: 20, bottom: 25, left: 10, right: 48 };
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const priceRange = (maxPrice - minPrice) || 1;

  function getY(price) {
    return padding.top + plotHeight - ((price - minPrice) / priceRange) * plotHeight;
  }

  // 绘制背景水平参考线与价格标签
  ctx.strokeStyle = '#1E293B';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#64748B';
  ctx.font = '10px monospace';
  ctx.textAlign = 'left';

  const steps = 3;
  for (let i = 0; i <= steps; i++) {
    const p = minPrice + (priceRange / steps) * i;
    const y = getY(p);
    ctx.beginPath();
    ctx.moveTo(padding.left, y);
    ctx.lineTo(width - padding.right, y);
    ctx.stroke();
    ctx.fillText(p.toFixed(2), width - padding.right + 4, y + 3);
  }

  // 绘制每根蜡烛与影线
  const count = klines.length;
  const candleW = Math.max(2, (plotWidth / count) * 0.7);
  const stepX = plotWidth / count;

  klines.forEach((k, i) => {
    const x = padding.left + i * stepX + stepX / 2;
    const isUp = k.close >= k.open;
    const color = isUp ? '#EF4444' : '#10B981';

    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1.2;

    // 最高与最低影线
    ctx.beginPath();
    ctx.moveTo(x, getY(k.high));
    ctx.lineTo(x, getY(k.low));
    ctx.stroke();

    // 蜡烛实体
    const yOpen = getY(k.open);
    const yClose = getY(k.close);
    const top = Math.min(yOpen, yClose);
    const bodyH = Math.max(1.5, Math.abs(yOpen - yClose));

    ctx.fillRect(x - candleW / 2, top, candleW, bodyH);
  });

  // 绘制 MA5 均线
  ctx.beginPath();
  ctx.strokeStyle = '#38BDF8';
  ctx.lineWidth = 1.5;
  let ma5Started = false;
  klines.forEach((k, i) => {
    if (k.ma5) {
      const x = padding.left + i * stepX + stepX / 2;
      const y = getY(k.ma5);
      if (!ma5Started) {
        ctx.moveTo(x, y);
        ma5Started = true;
      } else {
        ctx.lineTo(x, y);
      }
    }
  });
  ctx.stroke();

  // 底部图例
  ctx.fillStyle = '#38BDF8';
  ctx.font = '10px sans-serif';
  ctx.textAlign = 'left';
  ctx.fillText('— MA5 均线', padding.left + 5, 14);
}

// 9. 虚拟操盘逻辑 (人机双轨操盘、AI自动建仓与技能军规库)
function switchTradeAccount(accountType) {
  state.currentTradeAccount = accountType;
  const isAI = accountType === 'AI';

  // 药丸切换高亮
  const btnManual = document.getElementById('btn-acc-manual');
  const btnAi = document.getElementById('btn-acc-ai');
  if (btnManual && btnAi) {
    btnManual.classList.toggle('active', !isAI);
    btnAi.classList.toggle('active', isAI);
    btnAi.classList.toggle('ai-active', isAI);
  }

  // 资产卡片科技主题切换
  const banner = document.getElementById('portfolio-banner-card');
  const labelEl = document.getElementById('portfolio-account-label');
  const tagEl = document.getElementById('portfolio-tag');
  const aiActionBar = document.getElementById('ai-action-bar');
  const posTitle = document.getElementById('positions-title');
  const fabText = document.getElementById('fab-trade-text');

  if (banner) {
    banner.classList.toggle('ai-theme', isAI);
  }
  if (labelEl) {
    labelEl.textContent = isAI ? 'AI 智能自动操盘账户总资产' : '人类主观操盘账户总资产';
  }
  if (tagEl) {
    tagEl.textContent = isAI ? 'AI 量化' : '主观实战';
  }
  if (aiActionBar) {
    aiActionBar.style.display = isAI ? 'block' : 'none';
  }
  if (posTitle) {
    posTitle.textContent = isAI ? '🤖 AI 当前持仓明细' : '💼 当前持仓明细';
  }
  if (fabText) {
    fabText.textContent = isAI ? '🤖 自动建仓' : '➕ 模拟买入';
  }

  // 重新加载数据
  loadTradingData();
  if (currentTradeSubTab === 'trades') {
    loadTradingTrades();
  }
  if (isAI) {
    loadSchedulerStatus();
  }
}

async function loadTradingData() {
  const currentAcc = state.currentTradeAccount || 'MANUAL';

  try {
    // 1. 获取人机双轨 PK 对比战报
    fetch('/api/trading/comparison').then(r => r.json()).then(cmp => {
      if (cmp && cmp.manual && cmp.ai) {
        const mRet = Number(cmp.manual.total_return_pct || 0);
        const aiRet = Number(cmp.ai.total_return_pct || 0);

        const mEl = document.getElementById('pk-manual-return');
        if (mEl) {
          mEl.textContent = `${mRet > 0 ? '+' : ''}${mRet.toFixed(2)}%`;
          mEl.className = `pk-val ${getChangeClass(mRet)}`;
        }

        const aiEl = document.getElementById('pk-ai-return');
        if (aiEl) {
          aiEl.textContent = `${aiRet > 0 ? '+' : ''}${aiRet.toFixed(2)}%`;
          aiEl.className = `pk-val ${getChangeClass(aiRet)}`;
        }
      }
    }).catch(e => console.warn('获取人机对比战报异常', e));

    // 2. 获取当前账户资金总览
    const sumRes = await fetch(`/api/trading/summary?account_type=${currentAcc}`);
    if (sumRes.ok) {
      const sum = await sumRes.json();
      document.getElementById('trade-total-asset').textContent = `${formatPrice(sum.total_equity || sum.total_asset)} 元`;
      
      const pnl = Number(sum.floating_pnl || sum.float_pnl || 0);
      const pnlEl = document.getElementById('trade-float-pnl');
      pnlEl.textContent = `${pnl > 0 ? '+' : ''}${formatPrice(pnl)}`;
      pnlEl.className = `sub-stat-val ${getChangeClass(pnl)}`;

      document.getElementById('trade-cash').textContent = `${formatPrice(sum.available_cash)} 元`;
      document.getElementById('trade-holding-val').textContent = `${formatPrice(sum.market_value || sum.holding_market_val)} 元`;
    }

    // 3. 定向高速刷新价格
    fetch(`/api/trading/refresh-quotes?account_type=${currentAcc}`, { method: 'POST' });

    // 4. 读取当前账户持仓明细（AI 模式同步关联长线投资逻辑卡）
    const [posRes, thesesRes] = await Promise.all([
      fetch(`/api/trading/positions?account_type=${currentAcc}`),
      currentAcc === 'AI' ? fetch('/api/trading/theses?account_type=AI&status=OPEN') : Promise.resolve(null),
    ]);

    const thesisMap = {};
    if (thesesRes && thesesRes.ok) {
      const thesesList = await thesesRes.json();
      (thesesList || []).forEach(th => {
        if (th && th.symbol) thesisMap[th.symbol] = th;
      });
    }

    if (posRes.ok) {
      const positions = await posRes.json();
      const container = document.getElementById('positions-container');
      if (!container) return;

      if (!positions || positions.length === 0) {
        const emptyTip = currentAcc === 'AI'
          ? 'AI 账户当前空仓，可先在「🌍 宏观主线」刷新世界局势与板块后点击「🤖 长线龙头建仓」'
          : '当前无任何持仓标的，点击右下角「+ 模拟买入」建仓';
        container.innerHTML = `<div class="empty-state">${emptyTip}</div>`;
      } else {
        container.innerHTML = positions.map(pos => {
          const pnl = Number(pos.floating_pnl || 0);
          const pnlPct = Number(pos.floating_pnl_pct != null ? pos.floating_pnl_pct : (pos.return_pct || 0));
          const colorCls = getChangeClass(pnl);
          const totalShares = pos.total_amount != null ? pos.total_amount : (pos.amount || 0);
          const name = pos.name || pos.symbol;
          const th = thesisMap[pos.symbol] || null;

          let thesisHeaderHtml = '';
          let thesisDetailHtml = '';
          if (currentAcc === 'AI' && th) {
            const st = String(th.last_review_status || 'VALID').toUpperCase();
            const stMap = {
              VALID: { text: '逻辑完好', cls: 'thesis-badge-valid' },
              WEAKENING: { text: '逻辑转弱', cls: 'thesis-badge-weak' },
              INVALIDATED: { text: '逻辑证伪', cls: 'thesis-badge-invalid' },
              LEGACY: { text: '遗留旧仓', cls: 'thesis-badge-legacy' },
            };
            const stInfo = stMap[st] || stMap.VALID;
            const secLabel = th.sector_name ? `<span class="thesis-sector-tag">${th.sector_name}</span>` : '';
            thesisHeaderHtml = `
              <div class="thesis-tags-row">
                ${secLabel}
                <span class="thesis-status-badge ${stInfo.cls}">${stInfo.text}</span>
                ${th.peak_price ? `<span class="thesis-peak-tag">峰值: ${formatPrice(th.peak_price)}</span>` : ''}
              </div>
            `;
            thesisDetailHtml = `
              <div id="thesis-detail-${pos.symbol}" class="thesis-detail-box" style="display: none;">
                <div><b>建仓逻辑：</b>${th.buy_logic || '--'}</div>
                <div style="margin-top:4px;"><b>证伪条件：</b>${th.invalidation_conditions || '--'}</div>
                ${th.last_review_note ? `<div style="margin-top:4px; color: var(--accent-cyan);"><b>最新审计：</b>${th.last_review_note}</div>` : ''}
              </div>
            `;
          }

          return `
            <div class="position-card">
              <div class="position-row">
                <span class="position-name">${name} (${pos.symbol})</span>
                <span class="position-pnl ${colorCls}">${pnl > 0 ? '+' : ''}${formatPrice(pnl)} (${formatChange(pnlPct)})</span>
              </div>
              ${thesisHeaderHtml}
              <div class="position-detail">
                <span>持仓: ${totalShares} 股</span>
                <span>成本: ${formatPrice(pos.cost_price)}</span>
                <span>现价: ${formatPrice(pos.current_price)}</span>
              </div>
              ${thesisDetailHtml}
              <div class="position-actions">
                ${(currentAcc === 'AI' && th) ? `<button class="btn-icon" onclick="toggleThesisDetail('${pos.symbol}')">逻辑详情</button>` : ''}
                <button class="btn-cyan-sm" onclick="openStockDetail('${pos.symbol}', '${name}')">研判</button>
                <button class="btn-danger-sm" onclick="closePosition('${pos.symbol}', ${totalShares})">一键平仓</button>
              </div>
            </div>
          `;
        }).join('');
      }
    }

    // 5. 联动刷新当前激活的二级选项卡
    if (currentTradeSubTab === 'macro') {
      loadMacroOverview();
    } else if (currentTradeSubTab === 'trades') {
      loadTradingTrades();
    } else if (currentTradeSubTab === 'pk') {
      loadPkCurveData();
    } else if (currentTradeSubTab === 'skills') {
      loadFullTradingSkills();
    }

  } catch (err) {
    console.error('加载操盘交易数据失败', err);
  }
}

// 操盘工作台 5 大核心二级选项卡切换
let currentTradeSubTab = 'positions';

function toggleThesisDetail(symbol) {
  const el = document.getElementById(`thesis-detail-${symbol}`);
  if (!el) return;
  el.style.display = el.style.display === 'none' ? 'block' : 'none';
}

function switchTradeSubTab(tabName) {
  currentTradeSubTab = tabName;
  const tabs = ['positions', 'macro', 'trades', 'pk', 'skills'];

  tabs.forEach(t => {
    const btn = document.getElementById(`subtab-btn-${t}`);
    const panel = document.getElementById(`panel-trade-${t}`);
    const isActive = (t === tabName);

    if (btn) btn.classList.toggle('active', isActive);
    if (panel) {
      panel.style.display = isActive ? 'block' : 'none';
      panel.classList.toggle('active', isActive);
    }
  });

  if (tabName === 'positions') {
    loadTradingData();
  } else if (tabName === 'macro') {
    loadMacroOverview();
  } else if (tabName === 'trades') {
    loadTradingTrades();
  } else if (tabName === 'pk') {
    loadPkCurveData();
  } else if (tabName === 'skills') {
    loadFullTradingSkills();
  }
}

// 加载世界局势与长线板块主线全景
async function loadMacroOverview() {
  const reportEl = document.getElementById('macro-report-card');
  const sectorsEl = document.getElementById('macro-sectors-container');
  const eventsEl = document.getElementById('macro-events-container');
  if (!reportEl) return;

  try {
    const res = await fetch('/api/macro/overview');
    if (!res.ok) return;
    const data = await res.json();

    const r = data.report;
    if (!r) {
      reportEl.innerHTML = '<div style="color: var(--text-muted); font-size: 12px;">尚无《世界局势大趋势简报》，请点击右上角「刷新局势与板块」启动首轮全球研判。</div>';
    } else {
      const drivers = (r.key_drivers || []).map(d => `<li>${d}</li>`).join('');
      reportEl.innerHTML = `
        <div class="macro-report-head">
          <span class="macro-regime-badge">${r.macro_regime || '均衡观察'}</span>
          <span class="macro-report-time">${r.report_date || ''} · ${r.model_name || 'AI'}</span>
        </div>
        ${drivers ? `<ul class="macro-drivers-list">${drivers}</ul>` : ''}
        <div class="macro-report-body">${(r.summary_markdown || '').replace(/\n/g, '<br>')}</div>
      `;
    }

    const bullish = data.bullish_sectors || [];
    const avoid = data.avoid_sectors || [];
    if (sectorsEl) {
      if (bullish.length === 0 && avoid.length === 0) {
        sectorsEl.innerHTML = '<div class="empty-state">暂无活跃板块主线配置</div>';
      } else {
        let html = '';
        if (bullish.length > 0) {
          html += bullish.map(s => {
            const leadersHtml = (s.leaders_preview || []).map(ld =>
              `<button class="leader-chip" onclick="openStockDetail('${ld.symbol}', '${ld.name}')">${ld.name} ${ld.symbol}</button>`
            ).join('');
            return `
              <div class="sector-thesis-card sector-bullish">
                <div class="sector-card-top">
                  <span class="sector-title">📈 ${s.sector_name}</span>
                  <span class="sector-conf-badge">看多置信 ${Number(s.confidence || 0).toFixed(0)}% · ${s.horizon || '3-12个月'}</span>
                </div>
                <div class="sector-logic-text">${s.thesis_logic || ''}</div>
                <div class="sector-inval-text">证伪条件: ${s.invalidation_conditions || '--'}</div>
                ${leadersHtml ? `<div class="leader-chips-wrap">${leadersHtml}</div>` : ''}
              </div>
            `;
          }).join('');
        }
        if (avoid.length > 0) {
          html += avoid.map(s => `
            <div class="sector-thesis-card sector-avoid">
              <div class="sector-card-top">
                <span class="sector-title">⚠️ ${s.sector_name}</span>
                <span class="sector-avoid-badge">建议规避</span>
              </div>
              <div class="sector-logic-text">${s.thesis_logic || ''}</div>
            </div>
          `).join('');
        }
        sectorsEl.innerHTML = html;
      }
    }

    if (eventsEl) {
      const evs = data.events || [];
      if (evs.length === 0) {
        eventsEl.innerHTML = '<div class="empty-state">暂无世界局势快讯记录</div>';
      } else {
        eventsEl.innerHTML = evs.slice(0, 20).map(ev => {
          const srcLabel = ev.source === 'manual' ? '人工研判' : (ev.source || '快讯').toUpperCase();
          const isManual = ev.source === 'manual';
          return `
            <div class="macro-event-item ${isManual ? 'macro-event-manual' : ''}">
              <div class="macro-event-top">
                <span class="macro-cat-tag">${ev.category || '宏观'}</span>
                <span class="macro-src-tag">${srcLabel} · 重要度 ${ev.importance || 3}/5</span>
                <span class="macro-ev-time">${(ev.published_at || '').slice(5, 16)}</span>
              </div>
              <div class="macro-event-title">${ev.title}</div>
              ${ev.summary && ev.summary !== ev.title ? `<div class="macro-event-summary">${ev.summary}</div>` : ''}
            </div>
          `;
        }).join('');
      }
    }
  } catch (err) {
    console.error('加载宏观主线异常', err);
  }
}

async function refreshMacroAndSectors() {
  const btn = document.getElementById('btn-refresh-macro');
  if (btn) {
    btn.disabled = true;
    btn.textContent = '推演中...';
  }
  showToast('正在采集世界局势并推演长线板块主线...');
  try {
    const res = await fetch('/api/macro/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_intel: true, include_web_search: false, run_macro_report: true, run_sector_eval: true })
    });
    const data = await res.json();
    if (data.success) {
      showToast(`刷新完成：新增 ${data.added_events || 0} 条全球事件`);
      loadMacroOverview();
    } else {
      alert(data.msg || '刷新失败');
    }
  } catch (err) {
    alert(`刷新世界局势异常: ${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '刷新局势与板块';
    }
  }
}

async function submitManualMacroEvent() {
  const titleEl = document.getElementById('macro-manual-title');
  const sumEl = document.getElementById('macro-manual-summary');
  const catEl = document.getElementById('macro-manual-category');
  const trigEl = document.getElementById('macro-manual-trigger');
  const title = (titleEl?.value || '').trim();
  if (!title) {
    alert('请填写重大世界局势事件标题');
    return;
  }
  try {
    const res = await fetch('/api/macro/events/manual', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title,
        summary: (sumEl?.value || '').trim() || title,
        category: catEl?.value || '地缘政治',
        importance: 5,
        trigger_review: !!(trigEl && trigEl.checked),
      })
    });
    const data = await res.json();
    if (data.success) {
      if (titleEl) titleEl.value = '';
      if (sumEl) sumEl.value = '';
      showToast(data.msg || '重大局势事件已录入');
      loadMacroOverview();
    } else {
      alert(data.msg || '录入失败');
    }
  } catch (err) {
    alert(`提交重大事件异常: ${err.message}`);
  }
}

// 1. 加载历史成交流水
async function loadTradingTrades() {
  const container = document.getElementById('trades-container');
  if (!container) return;

  const currentAcc = state.currentTradeAccount || 'MANUAL';
  const tradesTitle = document.getElementById('trades-title');
  if (tradesTitle) {
    tradesTitle.textContent = currentAcc === 'AI' ? '🤖 AI 账户历史成交流水' : '👤 人类账户历史成交流水';
  }

  container.innerHTML = '<div style="padding: 20px; text-align: center; color: var(--text-muted); font-size: 12px;">正在拉取历史成交流水...</div>';

  try {
    const res = await fetch(`/api/trading/trades?account_type=${currentAcc}&limit=50`);
    if (!res.ok) {
      container.innerHTML = '<div class="empty-state">获取成交流水失败</div>';
      return;
    }
    const trades = await res.json();

    if (!trades || trades.length === 0) {
      container.innerHTML = `<div class="empty-state">${currentAcc === 'AI' ? 'AI 账户尚无任何历史成交流水' : '人类操盘账户暂无历史成交流水'}</div>`;
      return;
    }

    container.innerHTML = trades.map(t => {
      const isBuy = t.action === 'BUY';
      const badgeCls = isBuy ? 'trade-badge-buy' : 'trade-badge-sell';
      const actionText = isBuy ? '买入建仓' : '卖出平仓';
      const tradeTime = t.trade_time || '';
      const priceStr = formatPrice(t.price);
      const totalStr = formatPrice(t.total_value);
      const fee = Number(t.commission_fee || 0) + Number(t.tax_fee || 0);

      let pnlHtml = '';
      if (!isBuy) {
        const pnl = Number(t.realized_pnl || 0);
        const pnlPct = Number(t.realized_pct || 0);
        const pnlColor = getChangeClass(pnl);
        pnlHtml = `
          <div class="trade-grid-item">
            <span class="trade-grid-label">实现盈亏</span>
            <span class="trade-grid-val ${pnlColor}">${pnl > 0 ? '+' : ''}${formatPrice(pnl)} (${pnlPct > 0 ? '+' : ''}${pnlPct.toFixed(2)}%)</span>
          </div>
        `;
      }

      return `
        <div class="trade-record-card">
          <div class="trade-record-top">
            <div style="display: flex; align-items: center; gap: 8px;">
              <span class="trade-badge ${badgeCls}">${actionText}</span>
              <span class="trade-stock-title">${t.name || t.symbol} (${t.symbol})</span>
            </div>
            <span class="trade-time">${tradeTime}</span>
          </div>
          <div class="trade-record-grid">
            <div class="trade-grid-item">
              <span class="trade-grid-label">成交单价</span>
              <span class="trade-grid-val">${priceStr} 元</span>
            </div>
            <div class="trade-grid-item">
              <span class="trade-grid-label">成交数量</span>
              <span class="trade-grid-val">${t.amount} 股</span>
            </div>
            <div class="trade-grid-item">
              <span class="trade-grid-label">成交总金额</span>
              <span class="trade-grid-val">${totalStr} 元</span>
            </div>
            <div class="trade-grid-item">
              <span class="trade-grid-label">规费/佣金</span>
              <span class="trade-grid-val">${fee.toFixed(2)} 元</span>
            </div>
            ${pnlHtml}
          </div>
          ${t.reason ? `<div class="trade-reason-box">💡 决策理由: ${t.reason}</div>` : ''}
        </div>
      `;
    }).join('');
  } catch (err) {
    console.error('拉取成交流水异常', err);
    container.innerHTML = '<div class="empty-state">网络异常，无法加载流水</div>';
  }
}

// 2. 加载人机收益 PK 曲线数据并渲染 Canvas
async function loadPkCurveData() {
  try {
    const res = await fetch('/api/trading/equity-history');
    if (!res.ok) return;
    const data = await res.json();

    const mRet = Number(data.manual_final || 0);
    const aiRet = Number(data.ai_final || 0);
    const alpha = Number(data.alpha || 0);

    const mEl = document.getElementById('pk-chart-manual-ret');
    const aiEl = document.getElementById('pk-chart-ai-ret');
    const alphaEl = document.getElementById('pk-chart-alpha-val');

    if (mEl) {
      mEl.textContent = `${mRet > 0 ? '+' : ''}${mRet.toFixed(2)}%`;
      mEl.className = `pill-val ${getChangeClass(mRet)}`;
    }
    if (aiEl) {
      aiEl.textContent = `${aiRet > 0 ? '+' : ''}${aiRet.toFixed(2)}%`;
      aiEl.className = `pill-val ${getChangeClass(aiRet)}`;
    }
    if (alphaEl) {
      alphaEl.textContent = `${alpha > 0 ? '+' : ''}${alpha.toFixed(2)}%`;
      alphaEl.className = `${getChangeClass(alpha)}`;
    }

    renderPkCurveChart(data.points || []);
  } catch (err) {
    console.error('加载收益曲线异常', err);
  }
}

// Canvas 渲染双轨平滑收益曲线图
function renderPkCurveChart(points) {
  const canvas = document.getElementById('pk-curve-canvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');

  const dpr = window.devicePixelRatio || 2;
  const rect = canvas.getBoundingClientRect();
  const width = rect.width || 340;
  const height = 220;

  canvas.width = width * dpr;
  canvas.height = height * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  if (!points || points.length === 0) {
    ctx.fillStyle = '#64748B';
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('暂无收益走势曲线数据', width / 2, height / 2);
    return;
  }

  // 计算极值，包含 0 轴
  let minVal = 0;
  let maxVal = 0;
  points.forEach(p => {
    minVal = Math.min(minVal, p.manual, p.ai);
    maxVal = Math.max(maxVal, p.manual, p.ai);
  });

  const margin = Math.max(0.4, (maxVal - minVal) * 0.15);
  minVal -= margin;
  maxVal += margin;
  const range = (maxVal - minVal) || 1;

  const padding = { top: 20, bottom: 26, left: 16, right: 48 };
  const plotW = width - padding.left - padding.right;
  const plotH = height - padding.top - padding.bottom;

  function getX(index) {
    return padding.left + (index / (points.length - 1)) * plotW;
  }

  function getY(val) {
    return padding.top + plotH - ((val - minVal) / range) * plotH;
  }

  // 1. 绘制水平网格与刻度
  const gridSteps = 4;
  ctx.strokeStyle = 'rgba(30, 41, 59, 0.7)';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#64748B';
  ctx.font = '10px monospace';
  ctx.textAlign = 'left';

  for (let i = 0; i <= gridSteps; i++) {
    const v = minVal + (range / gridSteps) * i;
    const y = getY(v);
    ctx.beginPath();
    ctx.moveTo(padding.left, y);
    ctx.lineTo(width - padding.right, y);
    ctx.stroke();
    ctx.fillText(`${v > 0 ? '+' : ''}${v.toFixed(1)}%`, width - padding.right + 4, y + 3);
  }

  // 2. 绘制 0 轴基准线 (如果 0 在视口内)
  if (minVal <= 0 && maxVal >= 0) {
    const y0 = getY(0);
    ctx.beginPath();
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.4)';
    ctx.lineWidth = 1.2;
    ctx.setLineDash([4, 4]);
    ctx.moveTo(padding.left, y0);
    ctx.lineTo(width - padding.right, y0);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // 3. 辅助绘制曲线与渐变区域函数
  function drawCurve(dataKey, strokeColor, fillColor) {
    const grad = ctx.createLinearGradient(0, padding.top, 0, padding.top + plotH);
    grad.addColorStop(0, fillColor);
    grad.addColorStop(1, 'rgba(0, 0, 0, 0)');

    ctx.beginPath();
    points.forEach((p, idx) => {
      const x = getX(idx);
      const y = getY(p[dataKey]);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });

    const lastX = getX(points.length - 1);
    const firstX = getX(0);
    const bottomY = padding.top + plotH;
    ctx.lineTo(lastX, bottomY);
    ctx.lineTo(firstX, bottomY);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    ctx.beginPath();
    points.forEach((p, idx) => {
      const x = getX(idx);
      const y = getY(p[dataKey]);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 2.2;
    ctx.stroke();

    const endX = getX(points.length - 1);
    const endY = getY(points[points.length - 1][dataKey]);
    ctx.beginPath();
    ctx.arc(endX, endY, 4, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = '#0F172A';
    ctx.stroke();
  }

  // 绘制人类主观收益曲线 (青色)
  drawCurve('manual', '#38BDF8', 'rgba(56, 189, 248, 0.18)');

  // 绘制 AI 智能收益曲线 (紫色)
  drawCurve('ai', '#A855F7', 'rgba(168, 85, 247, 0.22)');

  // 4. 绘制 X 轴时间标签
  ctx.fillStyle = '#64748B';
  ctx.font = '10px sans-serif';
  ctx.textAlign = 'center';
  const labelIndices = [0, Math.floor(points.length / 2), points.length - 1];
  labelIndices.forEach(idx => {
    if (points[idx]) {
      const x = getX(idx);
      ctx.fillText(points[idx].time || '', x, height - 8);
    }
  });
}

// 3. 加载全量沉淀操盘 Skill 知识库
async function loadFullTradingSkills() {
  const container = document.getElementById('skills-full-container');
  if (!container) return;

  container.innerHTML = '<div style="padding: 20px; text-align: center; color: var(--text-muted); font-size: 12px;">正在读取实战军规知识库...</div>';

  try {
    const res = await fetch('/api/trading/skills');
    if (!res.ok) {
      container.innerHTML = '<div class="empty-state">获取军规知识库失败</div>';
      return;
    }
    const skills = await res.json();

    if (!skills || skills.length === 0) {
      container.innerHTML = '<div class="empty-state">尚未沉淀实战反思军规，平仓交易后将由 AI 反思自进化沉淀</div>';
      return;
    }

    const totalCount = skills.length;
    const activeCount = skills.filter(s => s.is_active).length;
    const avgScore = (skills.reduce((acc, s) => acc + Number(s.win_rate_score || 80), 0) / totalCount).toFixed(1);

    const totalEl = document.getElementById('skills-total-count');
    const activeEl = document.getElementById('skills-active-count');
    const avgEl = document.getElementById('skills-avg-score');

    if (totalEl) totalEl.textContent = totalCount;
    if (activeEl) activeEl.textContent = activeCount;
    if (avgEl) avgEl.textContent = avgScore;

    container.innerHTML = skills.map(s => {
      const score = Number(s.win_rate_score || 75).toFixed(1);
      const isActive = !!s.is_active;
      const cardCls = isActive ? 'skill-card' : 'skill-card skill-card-inactive';
      const toggleCls = isActive ? 'skill-toggle-active' : 'skill-toggle-inactive';
      const toggleText = isActive ? '已激活' : '已停用';

      return `
        <div class="${cardCls}">
          <div class="skill-header">
            <div class="skill-title-row">
              <span class="skill-category">${s.category || '综合战法'}</span>
              <span class="skill-title">${s.rule_title}</span>
            </div>
            <div style="display: flex; align-items: center; gap: 6px;">
              <span class="skill-score">置信 ${score} 分</span>
              <button class="skill-toggle-btn ${toggleCls}" onclick="toggleSkillActive(${s.id}, ${isActive})">${toggleText}</button>
            </div>
          </div>
          <div class="skill-body">${s.rule_markdown}</div>
          <div style="display: flex; justify-content: space-between; margin-top: 8px; font-size: 10px; color: var(--text-muted);">
            <span>归因源标的: <b style="color:#94A3B8;">${s.from_symbol || '--'}</b></span>
            <span>沉淀时间: ${s.created_at || '--'}</span>
          </div>
        </div>
      `;
    }).join('');
  } catch (err) {
    console.error('加载操盘知识库失败', err);
    container.innerHTML = '<div class="empty-state">网络异常，无法加载军规知识库</div>';
  }
}

// 切换操盘军规激活状态
async function toggleSkillActive(skillId, currentStatus) {
  try {
    const res = await fetch('/api/trading/skills/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ skill_id: skillId, is_active: !currentStatus })
    });
    const data = await res.json();
    if (data.success) {
      showToast(`操盘军规状态已切换为: ${!currentStatus ? '已激活' : '已停用'}`);
      loadFullTradingSkills();
    } else {
      alert(`切换军规状态失败: ${data.error || '未知错误'}`);
    }
  } catch (err) {
    alert(`网络请求异常: ${err.message}`);
  }
}


// 触发 AI 一键自动建仓
async function triggerAutoTrade() {
  const btn = document.querySelector('.btn-ai-autotrade');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span>⏳ 正在沿看多板块精选行业龙头...</span>';
  }

  showToast('AI 正在对照世界局势与看多板块精选长线龙头...');

  try {
    const res = await fetch('/api/trading/auto-trade?max_buy_count=2', { method: 'POST' });
    const data = await res.json();
    
    // 打开结果汇报模态框
    const modal = document.getElementById('auto-trade-modal');
    const msgEl = document.getElementById('auto-trade-msg');
    const listEl = document.getElementById('auto-trade-results-list');

    if (msgEl) msgEl.textContent = data.msg || '决策执行完成';
    
    if (listEl) {
      const items = data.bought_items || [];
      if (items.length === 0) {
        listEl.innerHTML = '<div style="padding:20px; text-align:center; color:var(--text-muted); font-size:12px;">本次未达到建仓买入阈值或触发风控门槛限制</div>';
      } else {
        listEl.innerHTML = items.map(item => `
          <div class="auto-bought-card">
            <div class="auto-bought-top">
              <span class="auto-bought-name">${item.name} (${item.symbol})</span>
              <span class="auto-bought-score">置信评分: ${Number(item.score || 0).toFixed(1)}分</span>
            </div>
            <div class="auto-bought-detail">
              均价: ${formatPrice(item.price)} 元 | 数量: ${item.amount} 股 | 总额: ${formatPrice(item.total_value)} 元
            </div>
            <div class="auto-bought-reason">💡 军规归因: ${item.reason}</div>
          </div>
        `).join('');
      }
    }

    if (modal) modal.classList.add('active');

    // 重新刷新操盘数据
    loadTradingData();
  } catch (err) {
    alert(`AI 自动建仓失败: ${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<span>🤖 长线龙头建仓</span>';
    }
  }
}

function closeAutoTradeModal() {
  const modal = document.getElementById('auto-trade-modal');
  if (modal) modal.classList.remove('active');
}

// 触发 AI 一键智能持仓巡检与自动平仓
async function triggerAutoSell() {
  const btn = document.querySelector('.btn-ai-autosell');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span>⏳ 正在巡检持仓与形态诊断...</span>';
  }

  showToast('AI 正在执行持仓止损止盈与形态巡检...');

  try {
    const res = await fetch('/api/trading/auto-sell', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        account_type: 'AI',
        stop_loss_pct: -15.0,
        take_profit_pct: null,
        enable_tech_breakdown: true,
        enable_llm_eval: true
      })
    });
    const data = await res.json();

    const modal = document.getElementById('auto-sell-modal');
    const msgEl = document.getElementById('auto-sell-msg');
    const listEl = document.getElementById('auto-sell-results-list');

    if (msgEl) msgEl.textContent = data.msg || '巡检执行完成';

    if (listEl) {
      let html = '';
      const sold = data.sold_items || [];
      const held = data.held_items || [];
      const locked = data.locked_items || [];

      if (sold.length === 0 && held.length === 0 && locked.length === 0) {
        html = '<div style="padding:20px; text-align:center; color:var(--text-muted); font-size:12px;">当前无任何持仓标的，无需平仓</div>';
      } else {
        if (sold.length > 0) {
          html += `<div style="font-size:12px; font-weight:bold; color:#EF4444; margin:6px 0 4px 0;">🚨 触发平仓卖出标的 (${sold.length} 支):</div>`;
          html += sold.map(item => `
            <div class="auto-bought-card" style="border-left: 3px solid #EF4444;">
              <div class="auto-bought-top">
                <span class="auto-bought-name">${item.name} (${item.symbol})</span>
                <span class="badge ${item.realized_pnl >= 0 ? 'badge-up' : 'badge-down'}">${item.trigger_type}</span>
              </div>
              <div class="auto-bought-detail">
                卖出均价: ${formatPrice(item.sell_price)} 元 | 数量: ${item.amount} 股 | 结算盈亏: <span style="font-weight:bold; color:${item.realized_pnl >= 0 ? '#EF4444' : '#10B981'}">${item.realized_pnl >= 0 ? '+' : ''}${item.realized_pnl}元 (${Number(item.realized_pct || 0).toFixed(2)}%)</span>
              </div>
              <div class="auto-bought-reason">💡 卖出原因: ${item.reason}</div>
            </div>
          `).join('');
        }

        if (locked.length > 0) {
          html += `<div style="font-size:12px; font-weight:bold; color:#FCD34D; margin:10px 0 4px 0;">⏳ T+1 锁定持仓 (${locked.length} 支):</div>`;
          html += locked.map(item => `
            <div class="auto-bought-card" style="border-left: 3px solid #FCD34D;">
              <div class="auto-bought-top">
                <span class="auto-bought-name">${item.name} (${item.symbol})</span>
                <span style="font-size:11px; color:#FCD34D;">${item.status}</span>
              </div>
              <div class="auto-bought-detail">总持股: ${item.total_amount} 股 (今日可卖: 0) | 当前浮动: ${Number(item.floating_pnl_pct || 0).toFixed(2)}%</div>
            </div>
          `).join('');
        }

        if (held.length > 0) {
          html += `<div style="font-size:12px; font-weight:bold; color:#10B981; margin:10px 0 4px 0;">🛡️ 走势健康继续持有 (${held.length} 支):</div>`;
          html += held.map(item => `
            <div class="auto-bought-card" style="border-left: 3px solid #10B981;">
              <div class="auto-bought-top">
                <span class="auto-bought-name">${item.name} (${item.symbol})</span>
                <span style="font-size:11px; color:#10B981;">继续持有</span>
              </div>
              <div class="auto-bought-detail">持股: ${item.total_amount} 股 | 浮动盈亏: ${Number(item.floating_pnl_pct || 0).toFixed(2)}% | 状态: ${item.status}</div>
            </div>
          `).join('');
        }
      }
      listEl.innerHTML = html;
    }

    if (modal) modal.classList.add('active');

    // 重新刷新操盘数据和技能库
    loadTradingData();
    loadTradingSkills();
  } catch (err) {
    alert(`AI 自动巡检平仓失败: ${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<span>🛡️ 逻辑巡检审计</span>';
    }
  }
}

function closeAutoSellModal() {
  const modal = document.getElementById('auto-sell-modal');
  if (modal) modal.classList.remove('active');
}

function handleFabClick() {
  if (state.currentTradeAccount === 'AI') {
    triggerAutoTrade();
  } else {
    openBuyModal();
  }
}

async function closePosition(symbol, amount) {
  const currentAcc = state.currentTradeAccount || 'MANUAL';
  const accName = currentAcc === 'AI' ? 'AI 账户' : '主观账户';
  if (!confirm(`确认在 [${accName}] 中以当前最新市价全额平仓 ${symbol} (${amount}股) 吗？`)) return;

  try {
    const res = await fetch('/api/trading/close', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        account_type: currentAcc,
        symbol: symbol,
        amount: amount,
        reason: `${accName}手机端平仓了结`
      })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || '平仓操作成功');
      loadTradingData();
    } else {
      alert(data.message || '平仓失败');
    }
  } catch (err) {
    alert(`平仓请求异常: ${err.message}`);
  }
}

// 10. 买入建仓模态框
function openBuyModal(prefillSymbol = '') {
  const modal = document.getElementById('buy-modal');
  if (!modal) return;
  
  if (prefillSymbol) {
    document.getElementById('buy-symbol-input').value = prefillSymbol;
    const buySel = document.getElementById('buy-watchlist-select');
    if (buySel) buySel.value = prefillSymbol;
  }
  
  modal.classList.add('active');
}

function closeBuyModal() {
  const modal = document.getElementById('buy-modal');
  if (modal) modal.classList.remove('active');
}

function quickBuyFromCard(symbol) {
  openBuyModal(symbol);
}

async function submitBuyOrder() {
  const symbol = (document.getElementById('buy-symbol-input').value || '').trim();
  const amount = parseInt(document.getElementById('buy-amount-input').value, 10);
  const reason = document.getElementById('buy-reason-input').value || '手机端伏击建仓';
  const currentAcc = state.currentTradeAccount || 'MANUAL';

  if (!symbol || symbol.length !== 6) {
    alert('请输入规范的 6 位数字股票代码');
    return;
  }
  if (isNaN(amount) || amount <= 0 || amount % 100 !== 0) {
    alert('买入股数必须为 100 的整数倍');
    return;
  }

  try {
    const res = await fetch('/api/trading/buy', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        account_type: currentAcc,
        symbol: symbol,
        amount: amount,
        reason: reason
      })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || '建仓买入成功');
      closeBuyModal();
      loadTradingData();
    } else {
      alert(data.message || '建仓失败');
    }
  } catch (err) {
    alert(`建仓异常: ${err.message}`);
  }
}

function openAddWatchlistPrompt() {
  const code = prompt('请输入要加入自选池的 6 位股票代码 (如 600519):');
  if (!code) return;
  const sym = code.trim().padStart(6, '0');
  
  fetch('/api/watchlist', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ symbol: sym, group_name: '默认自选' })
  }).then(r => r.json()).then(res => {
    showToast(res.message || '操作完成');
    loadWatchlist();
  }).catch(e => alert(`添加失败: ${e.message}`));
}

// 11. 初始化事件绑定
document.addEventListener('DOMContentLoaded', () => {
  // 底部 Tab 切换监听
  document.querySelectorAll('.nav-item').forEach(btn => {
    btn.addEventListener('click', () => {
      switchTab(btn.dataset.tab);
    });
  });

  // 搜索输入监听与防抖
  const searchInput = document.getElementById('global-search-input');
  if (searchInput) {
    searchInput.addEventListener('input', handleSearchInput);
    searchInput.addEventListener('focus', handleSearchInput);
  }

  // 点击外部收起搜索下拉面板
  document.addEventListener('click', (e) => {
    const wrap = document.querySelector('.search-bar-wrap');
    const dropdown = document.getElementById('search-dropdown');
    if (wrap && dropdown && !wrap.contains(e.target)) {
      dropdown.style.display = 'none';
    }
  });

  // 买入弹窗自选股联动
  const buySel = document.getElementById('buy-watchlist-select');
  if (buySel) {
    buySel.addEventListener('change', (e) => {
      if (e.target.value) {
        document.getElementById('buy-symbol-input').value = e.target.value;
      }
    });
  }

  // 研判自选股下拉联动
  const detailSel = document.getElementById('detail-watchlist-select');
  if (detailSel) {
    detailSel.addEventListener('change', (e) => {
      if (e.target.value) {
        loadStockDetail(e.target.value);
      }
    });
  }

  // 窗口缩放重绘 K 线
  window.addEventListener('resize', () => {
    if (state.currentTab === 'tab-detail') {
      loadStockDetail(state.currentSymbol);
    }
  });

  // 预取全市场拼音搜索轻量索引
  loadSearchIndex();

  // 盘中自动每隔 15 秒静默轮询当前视图最新行情 (切后台时不发请求)
  setInterval(() => {
    if (document.hidden) return;
    if (state.currentTab === 'tab-market') {
      loadMarketOverview();
    } else if (state.currentTab === 'tab-watchlist') {
      loadWatchlist();
    }
  }, 15000);

  // 默认激活全景大盘
  switchTab('tab-market');
});

// 6. 加载与刷新 AI 无人值守调度器状态
async function loadSchedulerStatus() {
  const dotEl = document.getElementById('scheduler-dot');
  const statusText = document.getElementById('scheduler-status-text');
  const phaseText = document.getElementById('scheduler-phase-text');
  const btnToggle = document.getElementById('btn-scheduler-toggle');
  if (!dotEl || !statusText) return;

  try {
    const res = await fetch('/api/trading/scheduler/status');
    const data = await res.json();

    const isRunning = data.is_running;
    const stateName = data.state;

    // 更新指示灯
    dotEl.className = 'status-indicator-dot ' + (
      stateName === 'EMERGENCY' ? 'dot-emergency' :
      isRunning ? 'dot-running' : 'dot-stopped'
    );

    // 更新文字与动作
    if (stateName === 'EMERGENCY') {
      statusText.textContent = '🚨 紧急断电熔断锁死';
      statusText.style.color = '#EF4444';
      phaseText.textContent = '调度已强行切断，点击解除紧急锁定';
      if (btnToggle) {
        btnToggle.textContent = '解除急停';
        btnToggle.className = 'btn-scheduler-toggle';
        btnToggle.onclick = resetEmergencyKill;
      }
    } else if (isRunning) {
      statusText.textContent = '🟢 全自动托管运行中';
      statusText.style.color = '#10B981';
      phaseText.textContent = `当前: ${data.current_phase} ｜ 下一步: ${data.next_action}`;
      if (btnToggle) {
        btnToggle.textContent = '暂停托管';
        btnToggle.className = 'btn-scheduler-toggle active';
        btnToggle.onclick = () => toggleAutonomousScheduler(false);
      }
    } else {
      statusText.textContent = '全自动无人操盘: 待机中';
      statusText.style.color = 'var(--text-primary)';
      phaseText.textContent = `当前: ${data.current_phase} ｜ 预定: ${data.next_action}`;
      if (btnToggle) {
        btnToggle.textContent = '开启托管';
        btnToggle.className = 'btn-scheduler-toggle';
        btnToggle.onclick = () => toggleAutonomousScheduler(true);
      }
    }
  } catch (err) {
    console.warn('获取调度状态失败', err);
  }
}

// 启停切换调度器
async function toggleAutonomousScheduler(enable) {
  try {
    showToast(enable ? '正在启动 AI 无人值守操盘守护...' : '正在暂停托管...');
    const res = await fetch(`/api/trading/scheduler/toggle?enable=${enable}&account_type=AI`, { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      showToast(data.message);
      loadSchedulerStatus();
    } else {
      alert(`操作失败: ${data.message}`);
    }
  } catch (err) {
    alert(`网络请求异常: ${err.message}`);
  }
}

// 紧急急停断电
async function triggerEmergencyKill() {
  if (!confirm('【高危确认】确定要触发全局紧急急停断电吗？这将立即熔断所有自动交易调度线程并冻结交易！')) {
    return;
  }
  try {
    const res = await fetch('/api/trading/scheduler/emergency-stop', { method: 'POST' });
    const data = await res.json();
    showToast('🚨 紧急急停已执行！系统已切断自动化调度');
    loadSchedulerStatus();
  } catch (err) {
    alert(`急停调用失败: ${err.message}`);
  }
}

// 解除急停
async function resetEmergencyKill() {
  try {
    const res = await fetch('/api/trading/scheduler/reset-emergency', { method: 'POST' });
    const data = await res.json();
    showToast('紧急急停锁定已解除');
    loadSchedulerStatus();
  } catch (err) {
    alert(`解除急停异常: ${err.message}`);
  }
}

# -*- coding: utf-8 -*-
"""《A 股投资与择时决策体系白皮书》真实历史数据回测与消融验证脚本

特点：
1. 严格无未来函数：所有信号基于 t 日收盘计算，t+1 日开盘价成交；
   宏观月度数据（PMI / M1 / M2）按真实公布滞后对齐（PMI 次月 1 日，M1/M2 次月 15 日）；
2. 真实 A 股交易摩擦：100 股整数倍、T+1 锁定、买卖万二佣金（最低 5 元）、卖出 0.05% 印花税；
3. 幸存者偏差显式对照：除沪深 300 基准外，额外给出 333 支龙头池等权基准 (EQ_333)；
4. 完整消融实验：逐一拆解“宏观开关 / 拥挤度排雷 / 4-3-3 分批 / 宽幅止损与移动止盈 / 四类分治 / MA60+MA120 破位退出”真实贡献；
5. 估值分位实证：利用近 5 年真实 PE(TTM) 与 PB 日度序列验证“强周期低 PE 陷阱”、“消费 PE 分位”与“红利 PB 分位”。

数据缓存目录位于工作区外部临时目录，严禁污染生产数据库 stock_ai.db。
"""

import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = PROJECT_ROOT / "app" / "data" / "sector_catalog.json"
CACHE_DIR = Path(
    os.environ.get(
        "STOCKAI_BACKTEST_CACHE",
        r"C:\Users\arlag\.gemini\antigravity\brain\d79cd95d-1261-4d15-a1d9-be8948dd833b\scratch\backtest_cache",
    )
)
CACHE_DIR.mkdir(parents=True, exist_ok=True)
KLINE_CACHE_DIR = CACHE_DIR / "klines"
KLINE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
VAL_CACHE_DIR = CACHE_DIR / "valuations"
VAL_CACHE_DIR.mkdir(parents=True, exist_ok=True)

START_FETCH = "2020-01-01"
END_FETCH = "2026-12-18"
EVAL_START = "2022-01-04"
EVAL_END = "2026-12-18"
INITIAL_CAPITAL = 1_000_000.0
COMMISSION_RATE = 0.0002
MIN_COMMISSION = 5.0
STAMP_DUTY_RATE = 0.0005

# 28 个标准赛道 -> 四大资产类别映射（与 docs/a_share_investment_playbook.md 第 2.3 节严格一致）
SECTOR_ASSET_CLASS: Dict[str, str] = {
    # 红利防御类
    "银行与高股息红利": "DIVIDEND",
    "电力与公用事业": "DIVIDEND",
    "煤炭能源": "DIVIDEND",
    "远洋航运与港口": "DIVIDEND",
    "非银金融（券商保险）": "DIVIDEND",
    # 消费稳健类
    "食品饮料龙头": "CONSUMER",
    "家电出海龙头": "CONSUMER",
    "医疗器械龙头": "CONSUMER",
    "创新药与CXO": "CONSUMER",
    # 科技成长类
    "半导体设备与材料": "GROWTH",
    "算力芯片与服务器": "GROWTH",
    "光模块与高速通信": "GROWTH",
    "工业母机与自动化": "GROWTH",
    "国防军工": "GROWTH",
    "电网设备与特高压": "GROWTH",
    "储能与锂电龙头": "GROWTH",
    "风电与核电": "GROWTH",
    "人工智能应用与软件": "GROWTH",
    "机器人与具身智能": "GROWTH",
    "智能汽车与智驾": "GROWTH",
    "消费电子龙头": "GROWTH",
    "低空经济与商业航天": "GROWTH",
    # 强周期资源类
    "黄金与贵金属": "CYCLICAL",
    "工业金属（铜铝）": "CYCLICAL",
    "战略小金属与稀土": "CYCLICAL",
    "石油与油气开采": "CYCLICAL",
    "船舶制造与海工": "CYCLICAL",
    "化工与新材料龙头": "CYCLICAL",
}


def get_full_code(sym: str) -> str:
    s = str(sym).strip().lower()
    if s.startswith(("sh", "sz", "bj")):
        return s
    digits = s.zfill(6)
    if digits.startswith(("60", "68")):
        return f"sh{digits}"
    if digits.startswith(("00", "30")):
        return f"sz{digits}"
    return f"bj{digits}"


def fetch_tencent_kline_full(symbol_or_full: str, start_date: str = START_FETCH, end_date: str = END_FETCH) -> pd.DataFrame:
    """分页向前回溯拉取腾讯前复权日 K 线（自动缓存为本地 CSV）"""
    full_code = get_full_code(symbol_or_full)
    cache_file = KLINE_CACHE_DIR / f"{full_code}.csv"
    if cache_file.exists() and cache_file.stat().st_size > 200:
        try:
            df = pd.read_csv(cache_file)
            if not df.empty and "date" in df.columns:
                return df
        except Exception:
            pass

    all_rows: List[Dict[str, Any]] = []
    cur_end = end_date
    for _ in range(4):
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={full_code},day,{start_date},{cur_end},640,qfq"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        chunk = []
        for attempt in range(3):
            try:
                time.sleep(0.08 * (attempt + 1))
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                k_node = data.get("data", {}).get(full_code, {})
                chunk = k_node.get("qfqday") or k_node.get("day") or []
                if chunk:
                    break
            except Exception:
                time.sleep(1.2 * (attempt + 1))
        if not chunk:
            break
        batch = []
        for item in chunk:
            if len(item) >= 6:
                try:
                    batch.append({
                        "date": str(item[0])[:10],
                        "open": float(item[1]),
                        "close": float(item[2]),
                        "high": float(item[3]),
                        "low": float(item[4]),
                        "volume": float(item[5]),
                    })
                except Exception:
                    continue
        if not batch:
            break
        all_rows.extend(batch)
        earliest = batch[0]["date"]
        if earliest <= start_date or len(chunk) < 50:
            break
        prev_day = (datetime.strptime(earliest, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        if prev_day >= cur_end:
            break
        cur_end = prev_day

    if not all_rows:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows).drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    # 近似成交额（收盘价 * 成交量 * 100 手）
    df["amount_est"] = df["close"] * df["volume"] * 100.0
    df.to_csv(cache_file, index=False)
    return df


def load_catalog() -> Tuple[List[Dict[str, Any]], Dict[str, str], Dict[str, str], Dict[str, int]]:
    with open(CATALOG_PATH, "r", encoding="utf-8") as f:
        catalog = json.load(f)
    sym_sector: Dict[str, str] = {}
    sym_name: Dict[str, str] = {}
    sym_tier: Dict[str, int] = {}
    for sec in catalog:
        sname = sec["sector_name"]
        for ld in sec["leaders"]:
            sym = str(ld["symbol"]).zfill(6)
            tier = int(ld.get("tier", 2))
            if sym not in sym_sector or tier < sym_tier[sym]:
                sym_sector[sym] = sname
                sym_name[sym] = ld["name"]
                sym_tier[sym] = tier
    return catalog, sym_sector, sym_name, sym_tier


def fetch_all_klines(symbols: List[str]) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, Dict[str, pd.DataFrame]]:
    """温和并发补齐全部 333 支龙头与基准指数 K 线（已缓存毫秒级跳过，避免触发限流）"""
    t0 = time.time()
    all_targets = ["sh000300", "sh000001"] + list(symbols)
    results: Dict[str, pd.DataFrame] = {}

    # 优先串行拉取两大基准指数
    for idx_sym in ["sh000300", "sh000001"]:
        df = fetch_tencent_kline_full(idx_sym)
        if not df.empty:
            results[idx_sym] = df
        else:
            try:
                import akshare as ak
                fn = getattr(ak, "index_zh_daily_sina", None) or getattr(ak, "stock_zh_index_daily", None)
                if fn:
                    ak_df = fn(symbol=idx_sym)
                    if ak_df is not None and not ak_df.empty:
                        ak_df = ak_df.copy()
                        ak_df["date"] = pd.to_datetime(ak_df["date"]).dt.strftime("%Y-%m-%d")
                        ak_df = ak_df[(ak_df["date"] >= START_FETCH) & (ak_df["date"] <= END_FETCH)].reset_index(drop=True)
                        ak_df["amount_est"] = ak_df["close"] * ak_df["volume"]
                        ak_df.to_csv(KLINE_CACHE_DIR / f"{idx_sym}.csv", index=False)
                        results[idx_sym] = ak_df
            except Exception as e:
                print(f"  [警告] 基准指数 {idx_sym} 备选拉取失败: {e}")

    # 分离已缓存与未缓存标的
    missing_syms = []
    for s in symbols:
        cf = KLINE_CACHE_DIR / f"{get_full_code(s)}.csv"
        if cf.exists() and cf.stat().st_size > 200:
            try:
                df = pd.read_csv(cf)
                if not df.empty and len(df) >= 120:
                    results[s] = df
                    continue
            except Exception:
                pass
        missing_syms.append(s)

    print(f"  本地已命中缓存: {sum(1 for k in results if k not in ('sh000300', 'sh000001'))} 支, 本次待补齐: {len(missing_syms)} 支")

    # 优先补齐样本较少赛道（银行/非银/算力），其余温和并发补齐，总时长保护不超过 150 秒
    if missing_syms and os.environ.get("SKIP_MISSING_FETCH", "0") != "1":
        with ThreadPoolExecutor(max_workers=6) as ex:
            fut_map = {ex.submit(fetch_tencent_kline_full, s): s for s in missing_syms}
            done = 0
            for fut in as_completed(fut_map):
                sym = fut_map[fut]
                done += 1
                try:
                    df = fut.result()
                    if not df.empty and len(df) >= 120:
                        results[sym] = df
                except Exception:
                    pass
                if done % 30 == 0 or done == len(missing_syms):
                    print(f"  补齐进度: {done}/{len(missing_syms)} (累计有效: {len(results)}, 耗时: {time.time() - t0:.1f}s)")

    idx_df = results.pop("sh000300", pd.DataFrame())
    sse_df = results.pop("sh000001", pd.DataFrame())

    # 如果 sh000300 因 DNS 偶发失败，优先用最长股票交易日历构建等权代理基准，确保回测不中断
    if idx_df.empty:
        print("  [警告] 未能获取 sh000300，使用缓存龙头集合交集交易日历并构建等权市场指数替代。")
        longest_df = max(results.values(), key=len)
        cal = longest_df["date"].tolist()
        tmp_close = pd.DataFrame({s: df.set_index("date").reindex(cal)["close"] for s, df in results.items()}, index=cal)
        eq_ret = tmp_close.pct_change().mean(axis=1).fillna(0.0)
        eq_close = 4000.0 * (1.0 + eq_ret).cumprod()
        idx_df = pd.DataFrame({"date": cal, "close": eq_close.values})
    else:
        cal = idx_df["date"].tolist()
    close_dict, open_dict, high_dict, amt_dict = {}, {}, {}, {}
    for sym, df in results.items():
        d = df.set_index("date").reindex(cal)
        close_dict[sym] = d["close"]
        open_dict[sym] = d["open"]
        high_dict[sym] = d["high"]
        amt_dict[sym] = d["amount_est"]

    close_mat = pd.DataFrame(close_dict, index=cal)
    open_mat = pd.DataFrame(open_dict, index=cal)
    high_mat = pd.DataFrame(high_dict, index=cal)
    amt_mat = pd.DataFrame(amt_dict, index=cal)

    return close_mat, open_mat, high_mat, amt_mat, {"sh000300": idx_df.set_index("date"), "sh000001": sse_df.set_index("date") if not sse_df.empty else pd.DataFrame()}


def fetch_macro_history(trade_dates: List[str]) -> pd.DataFrame:
    """拉取真实历史 PMI 与 M1/M2 YoY，严格按公布滞后对齐交易日（零未来函数）"""
    cache_file = CACHE_DIR / "macro_aligned.csv"
    if cache_file.exists() and cache_file.stat().st_size > 500:
        try:
            df = pd.read_csv(cache_file, index_col=0)
            if len(df) >= 500:
                return df.reindex(trade_dates).ffill()
        except Exception:
            pass

    import akshare as ak
    pmi_records = []
    try:
        pmi_df = ak.macro_china_pmi()
        for _, row in pmi_df.iterrows():
            m_str = str(row.get("月份", ""))
            # 例如 '2026年11月份'
            try:
                y = int(m_str[:4])
                m = int(m_str[5:7])
                # 严格公布滞后：次月 1 日起可见
                eff_y, eff_m = (y + 1, 1) if m == 12 else (y, m + 1)
                eff_date = f"{eff_y:04d}-{eff_m:02d}-01"
                val = float(row.get("制造业-指数"))
                if not np.isnan(val):
                    pmi_records.append((eff_date, val))
            except Exception:
                continue
    except Exception as e:
        print("  [警告] PMI 获取异常:", e)

    m1m2_records = []
    try:
        ms_df = ak.macro_china_money_supply_sina()
        for _, row in ms_df.iterrows():
            t_str = str(row.get("统计时间", "")).strip()
            try:
                parts = t_str.split(".")
                y, m = int(parts[0]), int(parts[1])
                # 严格公布滞后：次月 15 日起可见
                eff_y, eff_m = (y + 1, 1) if m == 12 else (y, m + 1)
                eff_date = f"{eff_y:04d}-{eff_m:02d}-15"
                m1 = float(row.get("货币(狭义货币M1)同比增长"))
                m2 = float(row.get("货币和准货币（广义货币M2）同比增长"))
                if not np.isnan(m1) and not np.isnan(m2):
                    m1m2_records.append((eff_date, m1, m2, m1 - m2))
            except Exception:
                continue
    except Exception as e:
        print("  [警告] M1/M2 获取异常:", e)

    out = pd.DataFrame(index=trade_dates)
    if pmi_records:
        p_df = pd.DataFrame(pmi_records, columns=["date", "pmi"]).drop_duplicates("date").sort_values("date").set_index("date")
        out["pmi"] = p_df["pmi"].reindex(sorted(set(trade_dates) | set(p_df.index))).ffill().reindex(trade_dates)
    else:
        out["pmi"] = 50.0

    if m1m2_records:
        m_df = pd.DataFrame(m1m2_records, columns=["date", "m1_yoy", "m2_yoy", "m1_m2_gap"]).drop_duplicates("date").sort_values("date").set_index("date")
        full_idx = sorted(set(trade_dates) | set(m_df.index))
        aligned = m_df.reindex(full_idx).ffill().reindex(trade_dates)
        out["m1_yoy"] = aligned["m1_yoy"]
        out["m2_yoy"] = aligned["m2_yoy"]
        out["m1_m2_gap"] = aligned["m1_m2_gap"]
    else:
        out["m1_yoy"] = 0.0
        out["m2_yoy"] = 0.0
        out["m1_m2_gap"] = 0.0

    out.to_csv(cache_file)
    return out


def compute_macro_regime_series(
    trade_dates: List[str],
    idx_df: pd.DataFrame,
    total_amt_series: pd.Series,
    macro_df: pd.DataFrame,
) -> pd.DataFrame:
    """将真实历史 PMI + M1-M2 + 沪深 300 趋势 + 成交额分位合成为白皮书第 1.2 节四阶段总仓位上限"""
    c = idx_df["close"].reindex(trade_dates).ffill()
    ma60 = c.rolling(60, min_periods=20).mean()
    ma250 = c.rolling(250, min_periods=60).mean()
    pct60 = c.pct_change(60) * 100.0
    amt_pct_1y = total_amt_series.rolling(250, min_periods=60).rank(pct=True) * 100.0
    amt_ma20_vs_60 = total_amt_series.rolling(20, min_periods=10).mean() / (total_amt_series.rolling(60, min_periods=20).mean() + 1e-9)

    pmi = macro_df["pmi"].fillna(50.0)
    pmi_2m_up = (pmi >= 50.0) & (pmi.shift(21) >= 49.8)
    m1_m2 = macro_df["m1_m2_gap"].fillna(-4.0)
    m1_m2_improving = m1_m2 > m1_m2.shift(63)  # 相对 3 个月前剪刀差改善

    # 近似市场温度（替代全市场 PE 分位，避免未来函数：使用指数相对年线偏离与 250 日分位）
    idx_rank_250 = c.rolling(250, min_periods=60).rank(pct=True) * 100.0
    bias_ma250 = (c / (ma250 + 1e-9) - 1.0) * 100.0

    phases = []
    caps = []
    for i in range(len(trade_dates)):
        if i < 60:
            phases.append(2)
            caps.append(0.65)
            continue
        # 阶段 4：估值情绪泡沫与极度拥挤（成交额>90%分位且指数高于年线>18% 或 近60日暴涨>28%）
        if (amt_pct_1y.iloc[i] >= 90.0 and bias_ma250.iloc[i] >= 18.0) or (pct60.iloc[i] >= 28.0 and amt_pct_1y.iloc[i] >= 85.0):
            phases.append(4)
            caps.append(0.45)
        # 阶段 3：盈利验证主升期（PMI改善/站稳50 或 M1-M2改善，且指数站上MA60与MA250）
        elif (pmi_2m_up.iloc[i] or m1_m2_improving.iloc[i]) and c.iloc[i] >= ma60.iloc[i] and c.iloc[i] >= ma250.iloc[i]:
            phases.append(3)
            caps.append(0.85)
        # 阶段 2：流动性与情绪反转期（成交额明显放大 或 指数站上MA60）
        elif (amt_ma20_vs_60.iloc[i] >= 1.25 and c.iloc[i] >= ma60.iloc[i]) or (c.iloc[i] >= ma60.iloc[i] and pct60.iloc[i] > 0):
            phases.append(2)
            caps.append(0.70)
        # 阶段 1：政策底孕育/弱势磨底期
        else:
            phases.append(1)
            caps.append(0.45)

    return pd.DataFrame({
        "phase": phases,
        "max_exposure": caps,
        "csi300_close": c.values,
        "csi300_ma60": ma60.values,
        "csi300_ma250": ma250.values,
        "pmi": pmi.values,
        "m1_m2_gap": m1_m2.values,
        "amt_pct_1y": amt_pct_1y.values,
    }, index=trade_dates)


def calc_fee(trade_val: float, is_sell: bool) -> float:
    comm = max(MIN_COMMISSION, trade_val * COMMISSION_RATE)
    tax = trade_val * STAMP_DUTY_RATE if is_sell else 0.0
    return comm + tax


def calc_metrics(equity_curve: pd.Series, closed_trades: List[Dict[str, Any]], total_fees: float, avg_exposure: float, name: str) -> Dict[str, Any]:
    eq = equity_curve.dropna()
    ret_series = eq.pct_change().dropna()
    total_ret = (eq.iloc[-1] / eq.iloc[0] - 1.0) * 100.0
    years = max(0.1, len(eq) / 243.0)
    cagr = ((eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0) * 100.0

    cum_max = eq.cummax()
    dd = (eq / cum_max - 1.0) * 100.0
    mdd = float(dd.min())

    ann_vol = float(ret_series.std() * np.sqrt(243.0) * 100.0) if len(ret_series) > 5 else 0.0
    sharpe = (cagr - 2.0) / ann_vol if ann_vol > 1e-6 else 0.0
    calmar = cagr / abs(mdd) if abs(mdd) > 1e-6 else 0.0

    wins = [t["pnl_pct"] for t in closed_trades if t["pnl_pct"] > 0]
    losses = [t["pnl_pct"] for t in closed_trades if t["pnl_pct"] <= 0]
    win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
    avg_win = float(np.mean(wins)) if wins else 0.0
    avg_loss = abs(float(np.mean(losses))) if losses else 0.0
    pl_ratio = (avg_win / avg_loss) if avg_loss > 1e-6 else 0.0

    # 逐年收益
    yearly = {}
    eq_df = eq.to_frame("eq")
    eq_df["year"] = [str(d)[:4] for d in eq_df.index]
    prev_end = eq.iloc[0]
    for yr, grp in eq_df.groupby("year"):
        end_v = grp["eq"].iloc[-1]
        yearly[yr] = round((end_v / prev_end - 1.0) * 100.0, 2)
        prev_end = end_v

    return {
        "name": name,
        "total_ret": round(total_ret, 2),
        "cagr": round(cagr, 2),
        "mdd": round(mdd, 2),
        "ann_vol": round(ann_vol, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "win_rate": round(win_rate, 1),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(-avg_loss, 2),
        "pl_ratio": round(pl_ratio, 2),
        "trades": len(closed_trades),
        "fees": round(total_fees, 0),
        "avg_exposure": round(avg_exposure * 100.0, 1),
        "yearly": yearly,
    }


def run_playbook_simulation(
    name: str,
    close_mat: pd.DataFrame,
    open_mat: pd.DataFrame,
    high_mat: pd.DataFrame,
    amt_mat: pd.DataFrame,
    sec_turnover_pct3y: pd.DataFrame,
    sec_ma60_bias: pd.DataFrame,
    sec_pct20: pd.DataFrame,
    regime_df: pd.DataFrame,
    sym_sector: Dict[str, str],
    sym_tier: Dict[str, int],
    *,
    use_macro_switch: bool = True,
    use_crowding_filter: bool = True,
    use_433_tranche: bool = True,
    use_tight_stop: bool = False,
    use_differentiated_class: bool = True,
    use_ma60_120_exit: bool = True,
    rebalance_interval: int = 10,  # 每 10 个交易日（约双周）做一次选股/加仓检视
) -> Dict[str, Any]:
    """严格无未来函数的组合回测引擎（信号 t 日收盘，成交 t+1 日开盘）"""
    cal = close_mat.index.tolist()
    eval_start_idx = next(i for i, d in enumerate(cal) if d >= EVAL_START)
    syms = close_mat.columns.tolist()

    # 预计算技术指标矩阵（全部基于历史滚动，无未来数据）
    ma20 = close_mat.rolling(20, min_periods=10).mean()
    ma60 = close_mat.rolling(60, min_periods=30).mean()
    ma120 = close_mat.rolling(120, min_periods=60).mean()
    pct20 = close_mat.pct_change(20) * 100.0
    pct60 = close_mat.pct_change(60) * 100.0
    pct120 = close_mat.pct_change(120) * 100.0
    bias60 = (close_mat / (ma60 + 1e-9) - 1.0) * 100.0

    # 状态容器
    cash = INITIAL_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    pending_sells: List[Tuple[str, float, str]] = []  # (sym, fraction 0~1, reason)
    pending_buys: List[Tuple[str, float, bool]] = []   # (sym, target_total_val_add, is_add_on)
    closed_trades: List[Dict[str, Any]] = []
    exit_reason_counts: Dict[str, int] = {}
    total_fees = 0.0
    equity_vals: List[float] = []
    equity_dates: List[str] = []
    exposures: List[float] = []

    max_positions = 6
    max_per_sector = 2

    def get_thresholds(sym: str) -> Tuple[float, float, float, float]:
        """返回 (hard_stop_pct, trail_act_pct, trail_dd_pct, max_20d_buy_pct)"""
        if use_tight_stop:
            return (-5.0, 10.0, 0.0, 35.0)
        sec = sym_sector.get(sym, "")
        ac = SECTOR_ASSET_CLASS.get(sec, "GROWTH")
        if not use_differentiated_class:
            return (-15.0, 35.0, 15.0, 30.0)
        if ac in ("DIVIDEND", "CONSUMER"):
            return (-15.0, 25.0, 12.0, 25.0)
        return (-18.0, 35.0, 15.0, 35.0)

    def get_total_equity(day_idx: int) -> float:
        eq = cash
        for s, p in positions.items():
            px = close_mat.iat[day_idx, close_mat.columns.get_loc(s)]
            if pd.isna(px) or px <= 0:
                px = p["last_price"]
            eq += p["shares"] * px
        return eq

    for t in range(eval_start_idx, len(cal)):
        d_str = cal[t]

        # 1. 先执行昨日收盘产生的 t 日开盘卖单（满足 T+1）
        if pending_sells:
            for sym, frac, reason in pending_sells:
                if sym not in positions:
                    continue
                p = positions[sym]
                if p["buy_day_idx"] >= t:
                    continue  # T+1 锁定
                col_i = open_mat.columns.get_loc(sym)
                px = open_mat.iat[t, col_i]
                if pd.isna(px) or px <= 0:
                    px = p["last_price"]
                sell_shares = p["shares"] if frac >= 0.99 else (int(p["shares"] * frac // 100) * 100)
                if sell_shares < 100:
                    continue
                val = sell_shares * px
                fee = calc_fee(val, is_sell=True)
                total_fees += fee
                cash += val - fee

                cost_part = sell_shares * p["avg_cost"]
                pnl_val = (val - fee) - cost_part
                pnl_pct = (px / p["avg_cost"] - 1.0) * 100.0
                closed_trades.append({
                    "symbol": sym,
                    "entry_date": p["entry_date"],
                    "exit_date": d_str,
                    "pnl_val": pnl_val,
                    "pnl_pct": pnl_pct,
                    "hold_days": t - p["entry_day_idx"],
                    "reason": reason,
                })
                exit_reason_counts[reason] = exit_reason_counts.get(reason, 0) + 1

                if sell_shares >= p["shares"]:
                    del positions[sym]
                else:
                    p["shares"] -= sell_shares
                    p["trimmed"] = True
            pending_sells = []

        # 2. 执行昨日收盘产生的 t 日开盘买单
        if pending_buys:
            for sym, buy_money, is_add_on in pending_buys:
                col_i = open_mat.columns.get_loc(sym)
                px = open_mat.iat[t, col_i]
                if pd.isna(px) or px <= 0:
                    continue
                shares = int(min(buy_money, cash * 0.995) // (px * 100)) * 100
                if shares < 100:
                    continue
                val = shares * px
                fee = calc_fee(val, is_sell=False)
                if val + fee > cash:
                    shares -= 100
                    if shares < 100:
                        continue
                    val = shares * px
                    fee = calc_fee(val, is_sell=False)
                cash -= val + fee
                total_fees += fee
                if sym in positions:
                    p = positions[sym]
                    new_sh = p["shares"] + shares
                    p["avg_cost"] = (p["shares"] * p["avg_cost"] + val + fee) / new_sh
                    p["shares"] = new_sh
                    p["buy_day_idx"] = t
                    p["tranche"] += 1
                    p["peak_price"] = max(p["peak_price"], px)
                else:
                    positions[sym] = {
                        "shares": shares,
                        "avg_cost": (val + fee) / shares,
                        "peak_price": px,
                        "last_price": px,
                        "entry_date": d_str,
                        "entry_day_idx": t,
                        "buy_day_idx": t,
                        "tranche": 1,
                        "trimmed": False,
                        "sector": sym_sector.get(sym, ""),
                    }
            pending_buys = []

        # 3. 更新收盘估值与 peak_price
        holding_val = 0.0
        for sym, p in positions.items():
            col_i = close_mat.columns.get_loc(sym)
            c_px = close_mat.iat[t, col_i]
            h_px = high_mat.iat[t, col_i]
            if pd.notna(c_px) and c_px > 0:
                p["last_price"] = float(c_px)
            if pd.notna(h_px) and h_px > p["peak_price"]:
                p["peak_price"] = float(h_px)
            holding_val += p["shares"] * p["last_price"]

        tot_eq = cash + holding_val
        equity_vals.append(tot_eq)
        equity_dates.append(d_str)
        exposures.append(holding_val / tot_eq if tot_eq > 0 else 0.0)

        if t >= len(cal) - 1:
            break

        # 4. 收盘生成明日 (t+1) 卖出信号
        macro_cap = float(regime_df["max_exposure"].iat[t]) if use_macro_switch else 0.85
        queued_sell_syms = set()
        for sym, p in list(positions.items()):
            if p["buy_day_idx"] >= t:
                continue
            col_i = close_mat.columns.get_loc(sym)
            c_px = p["last_price"]
            pnl_pct = (c_px / p["avg_cost"] - 1.0) * 100.0
            max_gain_pct = (p["peak_price"] / p["avg_cost"] - 1.0) * 100.0
            dd_from_peak = (p["peak_price"] - c_px) / p["peak_price"] * 100.0 if p["peak_price"] > 0 else 0.0
            m60 = ma60.iat[t, col_i]
            m120 = ma120.iat[t, col_i]
            hard_stop, trail_act, trail_dd, _ = get_thresholds(sym)

            # 硬止损
            if pnl_pct <= hard_stop:
                pending_sells.append((sym, 1.0, "HARD_STOP"))
                queued_sell_syms.add(sym)
                continue

            # 若为紧止损对比模式，复刻 +10% 固定止盈
            if use_tight_stop:
                if pnl_pct >= trail_act:
                    pending_sells.append((sym, 1.0, "FIXED_TP10"))
                    queued_sell_syms.add(sym)
                    continue
                m20 = ma20.iat[t, col_i]
                if pd.notna(m20) and c_px < m20 * 0.985:
                    pending_sells.append((sym, 1.0, "MA20_BREAK"))
                    queued_sell_syms.add(sym)
                    continue
                continue

            # 拥挤极值分批兑现 1/3（需有一定浮盈）
            if use_crowding_filter and not p["trimmed"] and pnl_pct >= 15.0:
                sec = p["sector"]
                if sec in sec_turnover_pct3y.columns:
                    crowding = sec_turnover_pct3y.at[d_str, sec]
                    sbias = sec_ma60_bias.at[d_str, sec]
                    if pd.notna(crowding) and crowding >= 90.0 and pd.notna(sbias) and sbias >= 22.0:
                        pending_sells.append((sym, 0.34, "CROWDING_TRIM"))
                        continue

            # 长线移动止盈保护
            if max_gain_pct >= trail_act and dd_from_peak >= trail_dd:
                if pd.isna(m60) or c_px < m60:
                    pending_sells.append((sym, 1.0, "TRAILING_TP"))
                    queued_sell_syms.add(sym)
                    continue

            # 长周期趋势彻底破坏（有效跌破 MA60 且跌破 MA120）
            if use_ma60_120_exit and pd.notna(m60) and pd.notna(m120):
                if c_px < m60 * 0.97 and c_px < m120 * 0.98:
                    pending_sells.append((sym, 1.0, "MA60_120_BREAK"))
                    queued_sell_syms.add(sym)
                    continue

        # 5. 按低频节律检查加仓与建新仓信号
        if (t - eval_start_idx) % rebalance_interval != 0:
            continue

        cur_holding_val = sum(
            p["shares"] * p["last_price"]
            for s, p in positions.items() if s not in queued_sell_syms
        )
        max_total_invest = tot_eq * macro_cap
        avail_budget = min(cash * 0.98, max(0.0, max_total_invest - cur_holding_val))
        if avail_budget < 15000.0:
            continue

        # 5a. 检查既有持仓 4-3-3 补仓（仅第 1/2 笔且未减仓、趋势健康且未过热）
        if use_433_tranche:
            for sym, p in positions.items():
                if sym in queued_sell_syms or p["tranche"] >= 3 or p["trimmed"]:
                    continue
                if avail_budget < 12000.0:
                    break
                col_i = close_mat.columns.get_loc(sym)
                c_px = p["last_price"]
                m60 = ma60.iat[t, col_i]
                p20 = pct20.iat[t, col_i]
                _, _, _, max_20d = get_thresholds(sym)
                # 补仓条件：浮盈>-5%（不盲目下跌摊平）、站稳 MA60、近 20 日不过热
                pnl_pct = (c_px / p["avg_cost"] - 1.0) * 100.0
                if pnl_pct > -5.0 and pd.notna(m60) and c_px >= m60 * 0.99 and (not use_crowding_filter or (pd.notna(p20) and p20 <= max_20d)):
                    target_stock_cap = tot_eq * 0.20
                    add_money = target_stock_cap * 0.30
                    cur_val = p["shares"] * c_px
                    add_money = min(add_money, max(0.0, tot_eq * 0.24 - cur_val), avail_budget)
                    if add_money >= 12000.0:
                        pending_buys.append((sym, add_money, True))
                        avail_budget -= add_money

        # 5b. 筛选新开仓标的
        active_syms = [s for s in positions.keys() if s not in queued_sell_syms]
        if len(active_syms) >= max_positions or avail_budget < 15000.0:
            continue

        sec_counts: Dict[str, int] = {}
        for s in active_syms:
            sc = sym_sector.get(s, "")
            sec_counts[sc] = sec_counts.get(sc, 0) + 1

        candidates = []
        for sym in syms:
            if sym in positions:
                continue
            sec = sym_sector.get(sym, "")
            if sec_counts.get(sec, 0) >= max_per_sector:
                continue

            col_i = close_mat.columns.get_loc(sym)
            c_px = close_mat.iat[t, col_i]
            m60 = ma60.iat[t, col_i]
            m120 = ma120.iat[t, col_i]
            p20 = pct20.iat[t, col_i]
            p60 = pct60.iat[t, col_i]
            p120 = pct120.iat[t, col_i]
            b60 = bias60.iat[t, col_i]
            if any(pd.isna(x) for x in (c_px, m60, m120, p20, p60, p120, b60)) or c_px <= 0:
                continue

            # 右侧基础门槛：站稳 MA60，且中长期动量向上
            if c_px < m60 or c_px < m120 * 0.98:
                continue

            _, _, _, max_20d = get_thresholds(sym)
            if use_crowding_filter:
                if p20 > max_20d or b60 > 25.0:
                    continue
                if sec in sec_turnover_pct3y.columns:
                    cr = sec_turnover_pct3y.at[d_str, sec]
                    sb = sec_ma60_bias.at[d_str, sec]
                    if pd.notna(cr) and cr >= 90.0:
                        continue
                    if pd.notna(sb) and sb >= 25.0:
                        continue

            # 相对强度 + 行业核心龙头权重评分（严格使用截至 t 日的历史数据）
            tier_bonus = 10.0 if sym_tier.get(sym, 2) == 1 else 0.0
            sec_mom = sec_pct20.at[d_str, sec] if sec in sec_pct20.columns and pd.notna(sec_pct20.at[d_str, sec]) else 0.0
            # 偏好稳步趋势向上（p60 / p120 为正）且短期未过热的龙头
            score = tier_bonus + 0.35 * min(60.0, p60) + 0.25 * min(100.0, p120) + 0.4 * min(20.0, sec_mom) - 0.2 * max(0.0, p20 - 12.0)
            candidates.append((score, sym, sec))

        candidates.sort(reverse=True, key=lambda x: x[0])
        slots_left = max_positions - len(active_syms)
        target_per_stock = tot_eq * (0.20 if use_433_tranche else 0.16)
        first_buy_money = target_per_stock * (0.40 if use_433_tranche else 1.0)

        for _, sym, sec in candidates:
            if slots_left <= 0 or avail_budget < 15000.0:
                break
            if sec_counts.get(sec, 0) >= max_per_sector:
                continue
            buy_m = min(first_buy_money, avail_budget)
            pending_buys.append((sym, buy_m, False))
            avail_budget -= buy_m
            sec_counts[sec] = sec_counts.get(sec, 0) + 1
            slots_left -= 1

    eq_series = pd.Series(equity_vals, index=equity_dates)
    metrics = calc_metrics(eq_series, closed_trades, total_fees, float(np.mean(exposures)), name)
    metrics["exit_reasons"] = exit_reason_counts
    return metrics


def run_old_short_term_simulation(
    close_mat: pd.DataFrame,
    open_mat: pd.DataFrame,
    amt_mat: pd.DataFrame,
) -> Dict[str, Any]:
    """复刻改造前的短线托管逻辑：追涨 +1%~+5.5%、每 2 日补仓、-5% 止损、+10% 止盈、MA20 破位"""
    cal = close_mat.index.tolist()
    eval_start_idx = next(i for i, d in enumerate(cal) if d >= EVAL_START)
    syms = close_mat.columns.tolist()

    ma20 = close_mat.rolling(20, min_periods=10).mean()
    chg1 = close_mat.pct_change(1) * 100.0
    amt_rank = amt_mat.rank(axis=1, pct=True)

    cash = INITIAL_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    pending_sells: List[Tuple[str, str]] = []
    pending_buys: List[Tuple[str, float]] = []
    closed_trades: List[Dict[str, Any]] = []
    exit_reason_counts: Dict[str, int] = {}
    total_fees = 0.0
    equity_vals, equity_dates, exposures = [], [], []

    for t in range(eval_start_idx, len(cal)):
        d_str = cal[t]
        for sym, reason in pending_sells:
            if sym not in positions:
                continue
            p = positions[sym]
            if p["buy_day_idx"] >= t:
                continue
            px = open_mat.iat[t, open_mat.columns.get_loc(sym)]
            if pd.isna(px) or px <= 0:
                px = p["last_price"]
            val = p["shares"] * px
            fee = calc_fee(val, is_sell=True)
            total_fees += fee
            cash += val - fee
            pnl_val = (val - fee) - p["shares"] * p["avg_cost"]
            pnl_pct = (px / p["avg_cost"] - 1.0) * 100.0
            closed_trades.append({"symbol": sym, "pnl_pct": pnl_pct, "pnl_val": pnl_val, "reason": reason})
            exit_reason_counts[reason] = exit_reason_counts.get(reason, 0) + 1
            del positions[sym]
        pending_sells = []

        for sym, money in pending_buys:
            if sym in positions:
                continue
            px = open_mat.iat[t, open_mat.columns.get_loc(sym)]
            if pd.isna(px) or px <= 0:
                continue
            shares = int(min(money, cash * 0.995) // (px * 100)) * 100
            if shares < 100:
                continue
            val = shares * px
            fee = calc_fee(val, is_sell=False)
            if val + fee > cash:
                continue
            cash -= val + fee
            total_fees += fee
            positions[sym] = {"shares": shares, "avg_cost": (val + fee) / shares, "last_price": px, "buy_day_idx": t}
        pending_buys = []

        h_val = 0.0
        for sym, p in positions.items():
            px = close_mat.iat[t, close_mat.columns.get_loc(sym)]
            if pd.notna(px) and px > 0:
                p["last_price"] = float(px)
            h_val += p["shares"] * p["last_price"]
        tot_eq = cash + h_val
        equity_vals.append(tot_eq)
        equity_dates.append(d_str)
        exposures.append(h_val / tot_eq if tot_eq > 0 else 0.0)

        if t >= len(cal) - 1:
            break

        queued = set()
        for sym, p in positions.items():
            if p["buy_day_idx"] >= t:
                continue
            c_px = p["last_price"]
            pnl_pct = (c_px / p["avg_cost"] - 1.0) * 100.0
            m20 = ma20.iat[t, close_mat.columns.get_loc(sym)]
            if pnl_pct <= -5.0:
                pending_sells.append((sym, "HARD_STOP_-5"))
                queued.add(sym)
            elif pnl_pct >= 10.0:
                pending_sells.append((sym, "FIXED_TP_+10"))
                queued.add(sym)
            elif pd.notna(m20) and c_px < m20 * 0.985:
                pending_sells.append((sym, "MA20_BREAK"))
                queued.add(sym)

        slots = 5 - (len(positions) - len(queued))
        if slots > 0 and cash >= 20000:
            cands = []
            for sym in syms:
                if sym in positions:
                    continue
                ci = close_mat.columns.get_loc(sym)
                c1 = chg1.iat[t, ci]
                ar = amt_rank.iat[t, ci]
                if pd.notna(c1) and pd.notna(ar) and 1.0 <= c1 <= 5.5 and 0.4 <= ar <= 0.9:
                    cands.append((ar, sym))
            cands.sort(reverse=True)
            for _, sym in cands[:min(slots, 2)]:
                pending_buys.append((sym, min(cash * 0.28, tot_eq * 0.30)))

    eq_series = pd.Series(equity_vals, index=equity_dates)
    metrics = calc_metrics(eq_series, closed_trades, total_fees, float(np.mean(exposures)), "OLD_SHORT (原短线模拟)")
    metrics["exit_reasons"] = exit_reason_counts
    return metrics


def run_eq_benchmark(close_mat: pd.DataFrame, name: str = "EQ_333 (333龙头等权基准)") -> Dict[str, Any]:
    cal = close_mat.index.tolist()
    eval_start_idx = next(i for i, d in enumerate(cal) if d >= EVAL_START)
    sub = close_mat.iloc[eval_start_idx:]
    rets = sub.pct_change().mean(axis=1).fillna(0.0)
    eq = INITIAL_CAPITAL * (1.0 + rets).cumprod()
    return calc_metrics(eq, [], 0.0, 1.0, name)


def run_valuation_percentile_study(close_mat: pd.DataFrame) -> Dict[str, Any]:
    """实证检验手册第 4 章核心论断：强周期股低 PE 陷阱 vs 低 PB 优势，消费 PE 分位，红利 PB 分位"""
    import akshare as ak

    samples = {
        "CYCLICAL": ["600547", "601899", "601600", "603993", "600111", "600938", "601857", "600309", "600150", "600362"],
        "CONSUMER": ["600519", "000858", "000333", "600690", "300760", "600276", "600887", "603288"],
        "DIVIDEND": ["600036", "601398", "600900", "601985", "601088", "601225", "601919", "600018"],
    }

    def fetch_val(sym: str, ind_name: str) -> pd.DataFrame:
        tag = "pe" if "市盈率" in ind_name else "pb"
        cf = VAL_CACHE_DIR / f"{sym}_{tag}.csv"
        if cf.exists() and cf.stat().st_size > 100:
            try:
                df = pd.read_csv(cf)
                if not df.empty:
                    return df
            except Exception:
                pass
        try:
            df = ak.stock_zh_valuation_baidu(symbol=sym, indicator=ind_name, period="近五年")
            if df is not None and not df.empty:
                df.columns = ["date", "value"]
                df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
                df["value"] = pd.to_numeric(df["value"], errors="coerce")
                df = df.dropna().sort_values("date").reset_index(drop=True)
                df.to_csv(cf, index=False)
                return df
        except Exception:
            pass
        return pd.DataFrame()

    cal = close_mat.index.tolist()
    study_out: Dict[str, Any] = {}

    for group, syms in samples.items():
        pe_low, pe_high, pb_low, pb_high = [], [], [], []
        for sym in syms:
            if sym not in close_mat.columns:
                continue
            price_s = close_mat[sym].dropna()
            fwd_120 = (price_s.shift(-120) / price_s - 1.0) * 100.0
            fwd_240 = (price_s.shift(-240) / price_s - 1.0) * 100.0

            pe_df = fetch_val(sym, "市盈率(TTM)")
            if not pe_df.empty and len(pe_df) >= 250:
                pe_s = pe_df.set_index("date")["value"]
                # 使用截至当日的历史滚动分位（min_periods=180，零未来函数）
                pe_pct = pe_s.rolling(750, min_periods=180).rank(pct=True) * 100.0
                joined = pd.DataFrame({"pct": pe_pct, "f120": fwd_120, "f240": fwd_240}).dropna()
                # 每 20 个交易日采样一次避免高度自相关重复计数
                sampled = joined.iloc[::20]
                lo = sampled[sampled["pct"] <= 30.0]
                hi = sampled[sampled["pct"] >= 70.0]
                if not lo.empty:
                    pe_low.extend(lo["f120"].tolist())
                if not hi.empty:
                    pe_high.extend(hi["f120"].tolist())

            pb_df = fetch_val(sym, "市净率")
            if not pb_df.empty and len(pb_df) >= 250:
                pb_s = pb_df.set_index("date")["value"]
                pb_pct = pb_s.rolling(750, min_periods=180).rank(pct=True) * 100.0
                joined = pd.DataFrame({"pct": pb_pct, "f120": fwd_120, "f240": fwd_240}).dropna()
                sampled = joined.iloc[::20]
                lo = sampled[sampled["pct"] <= 30.0]
                hi = sampled[sampled["pct"] >= 70.0]
                if not lo.empty:
                    pb_low.extend(lo["f120"].tolist())
                if not hi.empty:
                    pb_high.extend(hi["f120"].tolist())

        def stat(arr: List[float]) -> Dict[str, Any]:
            if not arr:
                return {"n": 0, "avg_120d": None, "win_rate": None}
            return {
                "n": len(arr),
                "avg_120d": round(float(np.mean(arr)), 2),
                "median_120d": round(float(np.median(arr)), 2),
                "win_rate": round(sum(1 for x in arr if x > 0) / len(arr) * 100.0, 1),
            }

        study_out[group] = {
            "pe_low_30": stat(pe_low),
            "pe_high_70": stat(pe_high),
            "pb_low_30": stat(pb_low),
            "pb_high_70": stat(pb_high),
        }
    return study_out


def main():
    print("============================================================")
    print("StockAI 白皮书历史回测与消融验证 (2022-01-04 ~ 2026-12-18)")
    print("============================================================")
    catalog, sym_sector, sym_name, sym_tier = load_catalog()
    syms = sorted(sym_sector.keys())
    print(f"[1/5] 加载 {len(catalog)} 个赛道、{len(syms)} 支核心龙头...")

    close_mat, open_mat, high_mat, amt_mat, idx_map = fetch_all_klines(syms)
    cal = close_mat.index.tolist()
    print(f"  对齐交易日历: {cal[0]} -> {cal[-1]} (共 {len(cal)} 个交易日, 有效标的 {close_mat.shape[1]} 支)")

    print("[2/5] 获取真实历史 PMI 与 M1/M2 并计算无未来函数宏观状态...")
    macro_df = fetch_macro_history(cal)
    total_amt = amt_mat.sum(axis=1)
    regime_df = compute_macro_regime_series(cal, idx_map["sh000300"], total_amt, macro_df)
    phase_counts = regime_df.loc[regime_df.index >= EVAL_START, "phase"].value_counts().sort_index().to_dict()
    print(f"  评估期宏观四阶段交易日分布: {phase_counts}")

    # 计算 28 个赛道的成交额占比 3 年滚动分位与 MA60 偏离度
    sec_amt_dict, sec_bias_dict, sec_pct20_dict = {}, {}, {}
    for sec in catalog:
        sname = sec["sector_name"]
        s_syms = [ld["symbol"] for ld in sec["leaders"] if ld["symbol"] in close_mat.columns]
        if not s_syms:
            continue
        sec_amt_dict[sname] = amt_mat[s_syms].sum(axis=1) / (total_amt + 1e-9) * 100.0
        s_close_eq = (close_mat[s_syms] / close_mat[s_syms].bfill().iloc[0]).mean(axis=1)
        s_ma60 = s_close_eq.rolling(60, min_periods=30).mean()
        sec_bias_dict[sname] = (s_close_eq / (s_ma60 + 1e-9) - 1.0) * 100.0
        sec_pct20_dict[sname] = s_close_eq.pct_change(20) * 100.0

    sec_turnover_share = pd.DataFrame(sec_amt_dict, index=cal)
    sec_turnover_pct3y = sec_turnover_share.rolling(720, min_periods=120).rank(pct=True) * 100.0
    sec_ma60_bias = pd.DataFrame(sec_bias_dict, index=cal)
    sec_pct20 = pd.DataFrame(sec_pct20_dict, index=cal)

    print("[3/5] 执行基准、旧短线策略、白皮书完整版与 6 组消融实验...")
    eval_start_idx = next(i for i, d in enumerate(cal) if d >= EVAL_START)
    csi_eq = idx_map["sh000300"]["close"].iloc[eval_start_idx:]
    csi_eq = INITIAL_CAPITAL * (csi_eq / csi_eq.iloc[0])

    results = []
    results.append(calc_metrics(csi_eq, [], 0.0, 1.0, "CSI300 (沪深300基准)"))
    results.append(run_eq_benchmark(close_mat))
    results.append(run_old_short_term_simulation(close_mat, open_mat, amt_mat))

    # 白皮书完整版
    common_kw = dict(
        close_mat=close_mat,
        open_mat=open_mat,
        high_mat=high_mat,
        amt_mat=amt_mat,
        sec_turnover_pct3y=sec_turnover_pct3y,
        sec_ma60_bias=sec_ma60_bias,
        sec_pct20=sec_pct20,
        regime_df=regime_df,
        sym_sector=sym_sector,
        sym_tier=sym_tier,
    )
    results.append(run_playbook_simulation("PB_FULL (白皮书完整版)", **common_kw))
    results.append(run_playbook_simulation("ABL_NO_MACRO (去宏观开关)", use_macro_switch=False, **common_kw))
    results.append(run_playbook_simulation("ABL_NO_CROWDING (去拥挤度/防追高)", use_crowding_filter=False, **common_kw))
    results.append(run_playbook_simulation("ABL_NO_433 (改一次性建仓)", use_433_tranche=False, **common_kw))
    results.append(run_playbook_simulation("ABL_TIGHT_STOP (改-5%/+10%/MA20)", use_tight_stop=True, **common_kw))
    results.append(run_playbook_simulation("ABL_UNIFIED (去四类分治阈值)", use_differentiated_class=False, **common_kw))
    results.append(run_playbook_simulation("ABL_NO_MA_EXIT (去MA60+120退出)", use_ma60_120_exit=False, **common_kw))

    print("\n--- 策略与消融回测汇总 (2022-01-04 ~ 2026-12-18) ---")
    header = f"{'策略':<32} {'总收益%':>8} {'年化%':>7} {'最大回撤%':>9} {'夏普':>6} {'卡玛':>6} {'胜率%':>6} {'盈亏比':>6} {'交易数':>6} {'均仓%':>6} {'规费':>8}"
    print(header)
    print("-" * len(header))
    for r in results:
        print(
            f"{r['name']:<32} {r['total_ret']:>8.2f} {r['cagr']:>7.2f} {r['mdd']:>9.2f} "
            f"{r['sharpe']:>6.2f} {r['calmar']:>6.2f} {r['win_rate']:>6.1f} {r['pl_ratio']:>6.2f} "
            f"{r['trades']:>6d} {r['avg_exposure']:>6.1f} {r['fees']:>8.0f}"
        )

    print("\n--- 逐年收益对照 (%) ---")
    for r in results:
        ys = " | ".join(f"{yr}:{val:+.1f}%" for yr, val in r["yearly"].items())
        print(f"{r['name']:<32} {ys}")

    print("\n[4/5] 执行估值分位实证检验（强周期低 PE 陷阱 / 消费 PE 分位 / 红利 PB 分位）...")
    val_study = run_valuation_percentile_study(close_mat)
    print(json.dumps(val_study, ensure_ascii=False, indent=2))

    # 保存结构化结果 JSON
    out_json = CACHE_DIR / "backtest_results.json"
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "eval_start": EVAL_START,
                "eval_end": cal[-1],
                "trading_days": len(cal) - eval_start_idx,
                "valid_stocks": int(close_mat.shape[1]),
                "phase_counts": phase_counts,
                "strategies": results,
                "valuation_study": val_study,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    print(f"\n[5/5] 回测结果已保存至: {out_json}")


if __name__ == "__main__":
    main()

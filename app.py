import streamlit as st
import baostock as bs
import akshare as ak
import pandas as pd
import numpy as np
import time
from datetime import datetime

st.set_page_config(page_title="个人全资产综合分析系统", layout="wide")
st.title("📈 个人股票与多资产综合分析系统")

# ==========================================
# 基础计算与解析函数
# ==========================================
def calc_percentile(series, current_value):
    if series is None or len(series) == 0 or pd.isna(current_value):
        return None
    clean = pd.to_numeric(series, errors='coerce').dropna()
    clean = clean[clean > 0]
    if len(clean) == 0:
        return None
    return float((clean < current_value).mean() * 100)

def _extract_pure_code(code):
    if "." in code:
        return code.split(".")[1]
    return code

def _parse_pct(value):
    """百分比字符串清理，兼容 '19.70%' / '14.03%' / False"""
    if value is None:
        return None
    s = str(value).strip()
    if s in ("False", "", "nan", "None", "--", "null", "None"):
        return None
    try:
        return float(s.replace("%", ""))
    except ValueError:
        return None

# ==========================================
# 股票行情与实时估值（Baostock）
# ==========================================
@st.cache_data(show_spinner=False)
def get_stock_comprehensive_data(code):
    bs.login()
    rs_basic = bs.query_stock_basic(code=code)
    ipo_date = "2016-01-01"
    stock_name = code
    if rs_basic.error_code == '0' and rs_basic.next():
        row = rs_basic.get_row_data()
        stock_name = row[1]
        ipo_date = row[2]

    today = datetime.now().strftime("%Y-%m-%d")
    rs = bs.query_history_k_data_plus(
        code, "date,close,peTTM,pbMRQ",
        start_date=ipo_date, end_date=today,
        frequency="d", adjustflag="3"
    )
    data = []
    while (rs.error_code == '0') & rs.next():
        data.append(rs.get_row_data())
    bs.logout()

    if not data:
        return None, ipo_date, stock_name

    df = pd.DataFrame(data, columns=rs.fields)
    for col in ['close', 'peTTM', 'pbMRQ']:
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['date'] = pd.to_datetime(df['date'])
    return df, ipo_date, stock_name

# ==========================================
# 财务指标抓取（同花顺解析 + 动态股息率重算）
# ==========================================
@st.cache_data(show_spinner=False)
def get_financial_data(code):
    pure_code = _extract_pure_code(code)
    latest_metrics = {"股息率(%)": None, "ROE(%)": None, "净利润增长率(%)": None}
    df_history = None

    # 1. 同花顺主要指标（主源）
    try:
        time.sleep(0.4)
        df_ths = ak.stock_financial_abstract_ths(symbol=pure_code, indicator="按报告期")
        if df_ths is not None and not df_ths.empty:
            df_ths = df_ths.copy()
            # 排序保证取最新一期
            if "报告期" in df_ths.columns:
                df_ths["报告期"] = pd.to_datetime(df_ths["报告期"], errors="coerce")
                df_ths = df_ths.sort_values("报告期", ascending=False).reset_index(drop=True)
            
            df_history = df_ths
            latest_row = df_ths.iloc[0]

            # 精确解析同花顺列名
            for col in df_ths.columns:
                c_str = str(col).strip()
                if "净资产收益率" in c_str and "摊薄" not in c_str:
                    latest_metrics["ROE(%)"] = _parse_pct(latest_row[col])
                elif "净利润同比增长率" in c_str:
                    latest_metrics["净利润增长率(%)"] = _parse_pct(latest_row[col])
    except Exception:
        pass

    # 2. 新浪财经备用补缺
    if latest_metrics["ROE(%)"] is None or latest_metrics["净利润增长率(%)"] is None:
        try:
            time.sleep(0.4)
            df_sina = ak.stock_financial_abstract(symbol=pure_code)
            if df_sina is not None and not df_sina.empty:
                df_sina = df_sina.copy()
                if "截止日期" in df_sina.columns:
                    df_sina["截止日期"] = pd.to_datetime(df_sina["截止日期"], errors="coerce")
                    df_sina = df_sina.sort_values("截止日期", ascending=False).reset_index(drop=True)
                latest_s = df_sina.iloc[0]
                for col in df_sina.columns:
                    c_str = str(col).strip()
                    if "净资产收益率" in c_str and "摊薄" not in c_str and latest_metrics["ROE(%)"] is None:
                        latest_metrics["ROE(%)"] = _parse_pct(latest_s[col])
                    elif "净利润增长率" in c_str and latest_metrics["净利润增长率(%)"] is None:
                        latest_metrics["净利润增长率(%)"] = _parse_pct(latest_s[col])
        except Exception:
            pass

    # 3. 动态股息率计算（近12个月每股累计派息 / 最新股价）
    try:
        time.sleep(0.4)
        df_div = ak.stock_fhps_detail_em(symbol=pure_code)
        if df_div is not None and not df_div.empty:
            # 过滤近12个月方案
            df_div["除权除息日"] = pd.to_datetime(df_div.get("除权除息日"), errors="coerce")
            cutoff = datetime.now() - pd.Timedelta(days=365)
            recent_div = df_div[df_div["除权除息日"] >= cutoff]
            
            # 优先用方案中直接给出的股息率做加总或取最新有效值
            div_ratio_col = next((c for c in df_div.columns if "股息率" in str(c)), None)
            if div_ratio_col:
                valid_divs = pd.to_numeric(recent_div[div_ratio_col], errors="coerce").dropna()
                if not valid_divs.empty:
                    # 若是年度分红且无多次派息，取最近一次；若多次，累计
                    latest_metrics["股息率(%)"] = float(valid_divs.sum() if len(valid_divs) <= 2 else valid_divs.iloc[-1])
    except Exception:
        pass

    return latest_metrics, df_history

# ==========================================
# 页面 1：单股深度分析
# ==========================================
def page_single_stock():
    code_input = st.text_input("请输入股票代码（如 sh.600519）", "sz.000333", key="single_input")
    if code_input:
        with st.spinner("正在获取历史数据与财务数据..."):
            df, ipo_date, stock_name = get_stock_comprehensive_data(code_input)
            if df is None or df.empty:
                st.error("未获取到行情数据，请检查代码格式。")
                return

            latest = df.iloc[-1]
            latest_metrics, df_history = get_financial_data(code_input)

            dv = latest_metrics.get("股息率(%)")
            roe = latest_metrics.get("ROE(%)")
            growth = latest_metrics.get("净利润增长率(%)")
            peg = (latest['peTTM'] / growth) if (latest['peTTM'] > 0 and growth and growth > 0) else None

            st.markdown(f"### {code_input} {stock_name}（上市：{ipo_date}）")
            st.caption(f"行情日期：{latest['date'].strftime('%Y-%m-%d')}")

            st.markdown("#### 💰 核心指标")
            # 添加PE和PB
            f1, f2, f3, f4, f5, f6 = st.columns(6)
            f1.metric("PE (TTM)", f"{latest['peTTM']:.2f}" if pd.notna(latest['peTTM']) else "-")
            f2.metric("PB (MRQ)", f"{latest['pbMRQ']:.2f}" if pd.notna(latest['pbMRQ']) else "-")
            f3.metric("股息率", f"{dv:.2f}%" if dv is not None else "-")
            f4.metric("ROE", f"{roe:.2f}%" if roe is not None else "-")
            f5.metric("净利润同比增长率", f"{growth:.2f}%" if growth is not None else "-")
            f6.metric("PEG", f"{peg:.2f}" if peg is not None else "-")

            st.divider()

            st.markdown("#### 📉 PE 历史分位")
            c1, c2, c3, c4 = st.columns(4)
            for col, label in zip([c1, c2, c3, c4], ["3年", "5年", "10年", "成立以来"]):
                val = calc_percentile(df['peTTM'].tail({"3年":750,"5年":1250,"10年":2500,"成立以来":len(df)}[label]), latest['peTTM'])
                col.metric(f"PE {label}", f"{val:.1f}%" if val is not None else "-")

            st.markdown("#### 📊 PB 历史分位")
            p1, p2, p3, p4 = st.columns(4)
            for col, label in zip([p1, p2, p3, p4], ["3年", "5年", "10年", "成立以来"]):
                val = calc_percentile(df['pbMRQ'].tail({"3年":750,"5年":1250,"10年":2500,"成立以来":len(df)}[label]), latest['pbMRQ'])
                col.metric(f"PB {label}", f"{val:.1f}%" if val is not None else "-")

            st.markdown("### 📈 历史估值走势")
            years = st.slider("时间长度（年）", 1, 15, 5)
            st.line_chart(df.tail(years * 250).set_index('date')[['peTTM', 'pbMRQ']])

            st.divider()
            st.markdown("#### 📋 历史财务数据（近10期）")
            if df_history is not None and not df_history.empty:
                cols = [c for c in ['报告期', '净利润同比增长率', '净资产收益率'] if c in df_history.columns]
                st.dataframe(df_history[cols].head(10), use_container_width=True, hide_index=True)
            else:
                st.info("暂无历史财务数据。")

# ==========================================
# 页面 2：多股批量筛选
# ==========================================
def page_batch_screen():
    st.sidebar.markdown("---")
    st.sidebar.header("📋 选股条件")
    codes_input = st.sidebar.text_area("股票代码 (逗号分隔)", "sh.600519,sz.000858,sh.601318", height=80)
    max_pe_pct = st.sidebar.slider("PE 5年分位低于", 0, 100, 100)
    max_peg = st.sidebar.slider("PEG 小于", 0.0, 5.0, 5.0, 0.1)
    min_dv = st.sidebar.slider("股息率大于(%)", 0.0, 10.0, 0.0)
    min_roe = st.sidebar.slider("ROE 大于(%)", 0.0, 50.0, 0.0)

    if st.sidebar.button("🚀 开始筛选"):
        code_list = [c.strip() for c in codes_input.replace('\n', ',').split(',') if c.strip()]
        results = []
        progress = st.progress(0)
        for i, code in enumerate(code_list):
            progress.progress((i+1)/len(code_list), text=f"分析 {code}...")
            df, _, name = get_stock_comprehensive_data(code)
            if df is not None and not df.empty:
                latest = df.iloc[-1]
                pe_pct = calc_percentile(df['peTTM'].tail(1250), latest['peTTM'])
                pb_pct = calc_percentile(df['pbMRQ'].tail(1250), latest['pbMRQ'])
            else:
                latest, pe_pct, pb_pct = pd.Series(), None, None
            metrics, _ = get_financial_data(code)
            dv, roe, growth = metrics.get("股息率(%)"), metrics.get("ROE(%)"), metrics.get("净利润增长率(%)")
            peg = (latest.get('peTTM', 0) / growth) if (latest.get('peTTM', 0) > 0 and growth and growth > 0) else None
            results.append({
                "代码": code, "名称": name,
                "PE分位(%)": round(pe_pct, 1) if pe_pct is not None else None,
                "PB分位(%)": round(pb_pct, 1) if pb_pct is not None else None,
                "股息率(%)": round(dv, 2) if dv is not None else None,
                "ROE(%)": round(roe, 2) if roe is not None else None,
                "增速(%)": round(growth, 2) if growth is not None else None,
                "PEG": round(peg, 2) if peg is not None else None,
            })
            time.sleep(0.5)
        progress.empty()
        df_res = pd.DataFrame(results)
        if max_pe_pct < 100: df_res = df_res[df_res["PE分位(%)"].isna() | (df_res["PE分位(%)"] <= max_pe_pct)]
        if max_peg < 5.0: df_res = df_res[df_res["PEG"].isna() | (df_res["PEG"] <= max_peg)]
        if min_dv > 0: df_res = df_res[df_res["股息率(%)"].isna() | (df_res["股息率(%)"] >= min_dv)]
        if min_roe > 0: df_res = df_res[df_res["ROE(%)"].isna() | (df_res["ROE(%)"] >= min_roe)]
        st.markdown("### 📊 筛选结果")
        st.dataframe(df_res, use_container_width=True, hide_index=True)

# ==========================================
# 页面 3：债券分析
# ==========================================
def page_bond():
    st.markdown("### 📉 中国 10 年期国债收益率")
    try:
        time.sleep(0.5)
        df = ak.bond_zh_us_yield_em()
        if not df.empty and '中国国债收益率10年' in df.columns:
            df['日期'] = pd.to_datetime(df['日期'])
            s = df.set_index('日期')['中国国债收益率10年'].dropna()
            st.line_chart(s, color="#FF4B4B")
            st.metric("最新收益率", f"{s.iloc[-1]:.4f}%")
    except Exception as e:
        st.error(f"获取失败: {e}")

# ==========================================
# 页面 4：REITs 分析
# ==========================================
@st.cache_data(show_spinner=False)
def get_reits_data():
    try:
        time.sleep(0.5); df = ak.reits_info_jsl()
        if df is not None and not df.empty: return df, "集思录"
    except Exception: pass
    try:
        time.sleep(1.0); df = ak.fund_reits_spot_em()
        if df is not None and not df.empty: return df, "东方财富"
    except Exception: pass
    return None, None

def page_reits():
    st.markdown("### 🏢 公募 REITs 全景分析")
    df_reits, source = get_reits_data()
    if df_reits is None or df_reits.empty:
        st.error("REITs 数据源当前均不可用，请稍后重试。"); return
    st.caption(f"来源：{source} | 共 {len(df_reits)} 只")

    code_col = next((c for c in ['代码','基金代码','证券代码'] if c in df_reits.columns), None)
    name_col = next((c for c in ['简称','名称','基金简称'] if c in df_reits.columns), None)
    if code_col and name_col:
        df_reits['_label'] = df_reits[code_col].astype(str) + " - " + df_reits[name_col].astype(str)
        sel = st.selectbox("🔍 搜索选择", df_reits['_label'].tolist(), key="reit_sel")
        row = df_reits[df_reits['_label'] == sel].iloc[0]
    else:
        sel = st.selectbox("🔍 搜索选择", df_reits.index.astype(str).tolist()); row = df_reits.loc[int(sel)]

    price = row.get(next((c for c in ['现价','最新价'] if c in row.index), None), None)
    chg = row.get(next((c for c in ['涨幅','涨跌幅'] if c in row.index), None), None)
    dy = _parse_pct(row.get(next((c for c in ['现金分派率','分派率','股息率'] if c in row.index), None)))
    nav = pd.to_numeric(row.get(next((c for c in ['净值','单位净值','NAV'] if c in row.index), None)), errors='coerce')
    pnav = (price / nav) if (price and nav and nav > 0) else None

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("最新价格", f"{price:.3f}" if price else "-")
    c2.metric("涨跌幅", f"{chg:.2f}%" if chg is not None else "-")
    c3.metric("现金分派率", f"{dy:.2f}%" if dy is not None else "-")
    c4.metric("P/NAV", f"{pnav:.2f}" if pnav is not None else "-")
    st.markdown("#### 📋 全量列表")
    show = [c for c in [code_col, name_col, '现价','最新价','涨跌幅','现金分派率','净值','成交额'] if c and c in df_reits.columns]
    st.dataframe(df_reits[show].style.format(precision=3, na_rep="-"), use_container_width=True, hide_index=True)

# ==========================================
# 页面 5：基金分析
# ==========================================
def page_fund():
    st.markdown("### 🧾 开放式基金分析")
    fund_code = st.text_input("输入 6 位基金代码", "000001", key="fund_input")
    if not fund_code: return
    with st.spinner("获取基金数据..."):
        try:
            time.sleep(0.5); df_nav = ak.fund_open_fund_info_em(symbol=fund_code, indicator="单位净值走势")
        except Exception: df_nav = None
        try:
            time.sleep(0.5); df_info = ak.fund_individual_basic_info_xq(symbol=fund_code)
            info = dict(zip(df_info["item"], df_info["value"])) if df_info is not None else {}
        except Exception: info = {}

        if info:
            st.markdown(f"#### {info.get('基金名称', fund_code)}")
            i1, i2, i3, i4 = st.columns(4)
            i1.metric("规模", info.get("最新规模", "-")); i2.metric("经理", info.get("基金经理", "-"))
            i3.metric("成立", info.get("成立时间", "-")); i4.metric("类型", info.get("基金类型", "-"))

        if df_nav is not None and not df_nav.empty:
            date_col = "净值日期" if "净值日期" in df_nav.columns else df_nav.columns[0]
            nav_col = "单位净值" if "单位净值" in df_nav.columns else df_nav.columns[1]
            df_nav[date_col] = pd.to_datetime(df_nav[date_col], errors="coerce")
            df_nav = df_nav.dropna(subset=[date_col, nav_col]).sort_values(date_col).reset_index(drop=True)
            df_nav['ret'] = df_nav[nav_col].pct_change()

            st.markdown("#### 📈 净值走势"); st.line_chart(df_nav.set_index(date_col)[nav_col])

            if len(df_nav) > 20:
                total_days = (df_nav[date_col].iloc[-1] - df_nav[date_col].iloc[0]).days
                total_ret = df_nav[nav_col].iloc[-1] / df_nav[nav_col].iloc[0] - 1
                ann_ret = (1 + total_ret) ** (365 / max(total_days, 1)) - 1
                ann_vol = df_nav['ret'].std() * np.sqrt(252)
                sharpe = (ann_ret - 0.02) / ann_vol if ann_vol > 0 else None
                cummax = df_nav[nav_col].cummax()
                max_dd = ((df_nav[nav_col] - cummax) / cummax).min()

                st.markdown("#### 📊 风险收益指标")
                k1, k2, k3, k4 = st.columns(4)
                k1.metric("年化收益率", f"{ann_ret*100:.2f}%"); k2.metric("最大回撤", f"{max_dd*100:.2f}%")
                k3.metric("夏普比率", f"{sharpe:.2f}" if sharpe is not None else "-"); k4.metric("年化波动率", f"{ann_vol*100:.2f}%")

                st.markdown("#### 📅 阶段收益")
                p1, p2, p3, p4, p5 = st.columns(5)
                for col, days, label in zip([p1,p2,p3,p4,p5], [21,63,126,252,756], ["近1月","近3月","近6月","近1年","近3年"]):
                    if len(df_nav) > days:
                        r = df_nav[nav_col].iloc[-1] / df_nav[nav_col].iloc[-days-1] - 1
                        col.metric(label, f"{r*100:.2f}%")
                    else: col.metric(label, "-")

                st.markdown("#### 📉 净值历史分位")
                q1, q2 = st.columns(2)
                for col, window, label in zip([q1, q2], [750, 1250], ["近3年", "近5年"]):
                    if len(df_nav) > window:
                        pct = calc_percentile(df_nav[nav_col].tail(window), df_nav[nav_col].iloc[-1])
                        col.metric(label, f"{pct:.1f}%" if pct is not None else "-")
                    else: col.metric(label, "-")
        else: st.info("未获取到基金净值数据。")

# ==========================================
# 页面 6：ETF 分析
# ==========================================
def page_etf():
    st.markdown("### 📦 场内 ETF 分析")
    etf_code = st.text_input("输入 6 位 ETF 代码", "510300", key="etf_input")
    if not etf_code: return
    with st.spinner("获取 ETF 行情..."):
        df = None
        try:
            time.sleep(0.5); prefix = "sh" if etf_code.startswith(("5","6")) else "sz"
            tx = ak.stock_zh_a_hist_tx(symbol=f"{prefix}{etf_code}", start_date="20200101", end_date="20500101", adjust="qfq")
            if tx is not None and not tx.empty:
                df = pd.DataFrame({
                    "日期": pd.to_datetime(tx["date"]), "开盘": tx["open"].astype(float),
                    "收盘": tx["close"].astype(float), "最高": tx["high"].astype(float),
                    "最低": tx["low"].astype(float), "成交量": tx["amount"].astype(float)
                })
        except Exception: pass
        if df is None or df.empty:
            try:
                time.sleep(0.5); prefix = "sh" if etf_code.startswith(("5","6")) else "sz"
                sina = ak.fund_etf_hist_sina(symbol=f"{prefix}{etf_code}")
                if sina is not None and not sina.empty:
                    df = sina.rename(columns={"date":"日期","open":"开盘","close":"收盘","high":"最高","low":"最低","volume":"成交量"})
                    df["日期"] = pd.to_datetime(df["日期"])
            except Exception as e: st.error(f"获取失败: {e}"); return

        if df is not None and not df.empty:
            df = df.sort_values("日期").reset_index(drop=True); latest = df.iloc[-1]
            e1, e2, e3 = st.columns(3)
            e1.metric("最新收盘", f"{latest['收盘']:.3f}"); e2.metric("日期", latest["日期"].strftime("%Y-%m-%d"))
            if len(df) >= 2:
                chg = (latest["收盘"] - df.iloc[-2]["收盘"]) / df.iloc[-2]["收盘"] * 100
                e3.metric("涨跌幅", f"{chg:.2f}%")
            st.markdown("#### 📈 历史收盘价"); st.line_chart(df.set_index("日期")["收盘"])
            with st.expander("近 20 日明细"): st.dataframe(df.tail(20), use_container_width=True, hide_index=True)
        else: st.info("未获取到 ETF 行情。")

# ==========================================
# 页面 7：指数估值
# ==========================================
@st.cache_data(show_spinner=False)
def get_index_valuation(index_name):
    pe_df, pb_df = None, None
    try: time.sleep(0.5); pe_df = ak.stock_index_pe_lg(symbol=index_name)
    except Exception: pass
    try: time.sleep(0.5); pb_df = ak.stock_index_pb_lg(symbol=index_name)
    except Exception: pass
    return pe_df, pb_df

@st.cache_data(show_spinner=False)
def get_index_valuation_csindex(code):
    try: time.sleep(0.5); return ak.index_value_csindex(symbol=code)
    except Exception: return None

@st.cache_data(show_spinner=False)
def get_index_valuation_sina(code):
    try: time.sleep(0.5); return ak.stock_zh_index_value_sina(symbol=code)
    except Exception: return None

def page_index():
    st.markdown("### 📐 指数估值与多维度历史分位")
    common = ["沪深300","中证500","上证50","创业板50","中证1000","上证红利","中证800","科创50","中证100","中证2000"]
    index_name = st.selectbox("常用指数", common, key="idx_sel")
    custom = st.text_input("或输入指数代码（如 000905）", "", key="idx_custom")

    if custom:
        target = custom.strip(); st.info(f"查询代码：{target}")
        df = get_index_valuation_csindex(target); source_label = "中证指数官网"
        if df is None or df.empty:
            df = get_index_valuation_sina(target); source_label = "新浪财经"
        if df is None or df.empty:
            st.error(f"未获取到 {target} 的估值数据（中证与新浪接口均失败）。"); return

        st.markdown(f"#### {df['指数中文简称'].iloc[0] if '指数中文简称' in df.columns else target} — 近期估值（{source_label}）")
        pe_col = "市盈率1" if "市盈率1" in df.columns else df.columns[4]
        pb_col = next((c for c in ["市净率","PB"] if c in df.columns), None)
        v1, v2, v3 = st.columns(3)
        v1.metric("最新 PE", f"{df.iloc[0][pe_col]:.2f}" if pd.notna(df.iloc[0][pe_col]) else "-")
        v2.metric("最新 PB", f"{df.iloc[0][pb_col]:.2f}" if pb_col and pd.notna(df.iloc[0][pb_col]) else "暂无")
        v3.metric("最新股息率", f"{df.iloc[0].get('股息率1','N/A')}")
        st.dataframe(df.head(20), use_container_width=True, hide_index=True)
        st.caption("⚠️ 中证/新浪接口仅返回近期数据，无法计算长周期历史分位。如需分位，请使用上方下拉框选择。"); return

    with st.spinner(f"获取 {index_name} 估值..."):
        df_pe, df_pb = get_index_valuation(index_name)
        if (df_pe is None or df_pe.empty) and (df_pb is None or df_pb.empty):
            st.warning(f"未获取到 {index_name} 估值，请尝试自定义代码。"); return

        if df_pe is not None and not df_pe.empty:
            pe_col = "滚动市盈率" if "滚动市盈率" in df_pe.columns else df_pe.columns[-1]
            df_pe["日期"] = pd.to_datetime(df_pe["日期"], errors="coerce"); df_pe["PE"] = pd.to_numeric(df_pe[pe_col], errors="coerce")
            clean = df_pe[["日期","PE"]].dropna().sort_values("日期")
        else: clean = pd.DataFrame()

        if df_pb is not None and not df_pb.empty:
            pb_col = "市净率" if "市净率" in df_pb.columns else df_pb.columns[-1]
            df_pb["日期"] = pd.to_datetime(df_pb["日期"], errors="coerce"); df_pb["PB"] = pd.to_numeric(df_pb[pb_col], errors="coerce")
            clean_pb = df_pb[["日期","PB"]].dropna().sort_values("日期")
        else: clean_pb = pd.DataFrame()

        col_a, col_b = st.columns(2)
        with col_a:
            st.markdown(f"#### {index_name} — PE")
            if not clean.empty:
                lp = clean["PE"].iloc[-1]; st.metric("最新 PE", f"{lp:.2f}")
                p1, p2, p3, p4 = st.columns(4)
                for col, lbl in zip([p1,p2,p3,p4], ["3年","5年","10年","成立以来"]):
                    val = calc_percentile(clean["PE"].tail({"3年":750,"5年":1250,"10年":2500,"成立以来":len(clean)}[lbl]), lp)
                    col.metric(lbl, f"{val:.1f}%" if val is not None else "-")
                st.line_chart(clean.set_index("日期")["PE"], color="#29B6F6")

        with col_b:
            st.markdown(f"#### {index_name} — PB")
            if not clean_pb.empty:
                lp = clean_pb["PB"].iloc[-1]; st.metric("最新 PB", f"{lp:.2f}")
                p1, p2, p3, p4 = st.columns(4)
                for col, lbl in zip([p1,p2,p3,p4], ["3年","5年","10年","成立以来"]):
                    val = calc_percentile(clean_pb["PB"].tail({"3年":750,"5年":1250,"10年":2500,"成立以来":len(clean_pb)}[lbl]), lp)
                    col.metric(lbl, f"{val:.1f}%" if val is not None else "-")
                st.line_chart(clean_pb.set_index("日期")["PB"], color="#FFA726")

# ==========================================
# 主程序：Tab 组装
# ==========================================
tabs = st.tabs(["🔍 单股深度分析","📊 多股批量筛选","🏛️ 债券分析","🏢 REITs 分析","🧾 基金分析","📦 ETF 分析","📐 指数估值"])
with tabs[0]: page_single_stock()
with tabs[1]: page_batch_screen()
with tabs[2]: page_bond()
with tabs[3]: page_reits()
with tabs[4]: page_fund()
with tabs[5]: page_etf()
with tabs[6]: page_index()
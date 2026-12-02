import os
import yfinance as yf
import pandas as pd
import mplfinance as mpf
import requests
import time
from datetime import datetime
import pytz
from smartmoneyconcepts import smc
from google import genai
from google.genai import types

# ==========================================
# 1. إعدادات المضاربة الاحترافية وإدارة المخاطر
# ==========================================
MAX_SL_DOLLARS = 10.0            # أقصى مسافة وقف خسارة مسموحة ($10)
TP1_DOLLARS = 7.0                # الهدف الأول السريع ($7 لتأمين الصفقة)
TP2_DOLLARS = 14.0               # الهدف الثاني ($14 لاقتناص كامل الموجة)
MIN_ATR_VOLATILITY = 1.8         # أقل تذبذب مقبول على فريم 15m لتجنب السوق الميت
CHECK_INTERVAL_MINUTES = 5       # فحص كل 5 دقائق
DEFAULT_SPOT_OFFSET = -30.60     # الفارق الافتراضي بين العقود الآجلة GC=F والسعر الفوري XAUUSD

# قراءة المفاتيح بأمان من GitHub Secrets
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "gold-bot-9921").strip()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
last_sent_signal_id = None
last_heartbeat_date = None

def get_spot_offset(futures_price):
    """حساب الفارق اللحظي بين العقود الآجلة (GC=F) والسعر الفوري (XAUUSD) تلقائياً"""
    try:
        spot_df = yf.download("XAUUSD=X", period="1d", interval="5m", progress=False)
        if not spot_df.empty:
            spot_df.columns = [col[0].lower() if isinstance(col, tuple) else col.lower() for col in spot_df.columns]
            spot_price = float(spot_df['close'].dropna().iloc[-1])
            diff = spot_price - futures_price
            # التأكد أن الفارق منطقي (بين -60 و +10 دولار)
            if -60.0 <= diff <= 10.0:
                return round(diff, 2)
    except Exception:
        pass
    return DEFAULT_SPOT_OFFSET

def check_news_with_gemini(setup_type, current_price, quality_tag):
    """فحص الأخبار العاجلة خلال الـ 60 دقيقة القادمة فقط"""
    if not ai_client:
        return True, "تم تخطي فحص الأخبار (مفتاح API غير مضاف في Secrets)."

    prompt = (
        f"أنت محلل مضاربة يومية (Scalping) في الذهب (XAUUSD). السعر الفوري الحالي ${current_price:.2f}. "
        f"رصد البوت {quality_tag} من نوع {setup_type}. "
        f"ابحث في أخبار اليوم: هل يوجد خبر اقتصادي أمريكي شديد التأثير (CPI, FOMC, NFP, PPI, Powell) "
        f"سيصدر خلال الـ 60 دقيقة القادمة أو صدر للتو، أو تصعيد جيوسياسي مفاجئ الآن؟ "
        f"ابدأ إجابتك بكلمة واحدة فقط: 'مسموح' أو 'خطر'، ثم سطر واحد يشرح السبب بالعربية."
    )

    try:
        response = ai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[{"google_search": {}}],
                temperature=0.2
            )
        )
        reply = response.text.strip()
        return reply.startswith("مسموح"), reply
    except Exception as e:
        return True, f"تنبيه مفتاح API: تأكد من تحديث GEMINI_API_KEY في Secrets ({str(e)[:60]})."

def send_phone_alert(title, message, chart_path=None, priority="high", tags="chart_with_upwards_trend,moneybag"):
    """إرسال إشعار نصي وصورة الشارت إلى تطبيق ntfy"""
    try:
        requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=message.encode('utf-8'),
            headers={
                "Title": title.encode('utf-8'),
                "Priority": priority,
                "Tags": tags
            },
            timeout=10
        )
        if chart_path and os.path.exists(chart_path):
            with open(chart_path, "rb") as img:
                requests.put(
                    f"https://ntfy.sh/{NTFY_TOPIC}",
                    data=img,
                    headers={"Filename": "gold_pro_chart.png"},
                    timeout=15
                )
        print(">>> تم إرسال الإشعار إلى هاتفك بنجاح!")
    except Exception as e:
        print(f"تعذر إرسال الإشعار: {e}")

def get_clean_data(ticker, period, interval):
    df = yf.download(ticker, period=period, interval=interval, progress=False)
    df.columns = [col[0].lower() if isinstance(col, tuple) else col.lower() for col in df.columns]
    df = df[['open', 'high', 'low', 'close', 'volume']].dropna()
    if df.index.tz is None:
        df.index = df.index.tz_localize('UTC')
    df.index = df.index.tz_convert('Asia/Baghdad')
    return df

def calculate_atr(df, period=14):
    high_low = df['high'] - df['low']
    high_close = (df['high'] - df['close'].shift()).abs()
    low_close = (df['low'] - df['close'].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return float(tr.rolling(period).mean().iloc[-1])

def get_liquidity_levels(df_15m, now_baghdad):
    """حساب مستويات PDH/PDL ومدى جلسة آسيا (03:00 - 10:00 بتوقيت بغداد)"""
    today_date = now_baghdad.date()
    prev_days = df_15m[df_15m.index.date < today_date]
    if prev_days.empty:
        return None

    last_trading_date = prev_days.index.date[-1]
    prev_day_df = prev_days[prev_days.index.date == last_trading_date]
    pdh = float(prev_day_df['high'].max())
    pdl = float(prev_day_df['low'].min())

    today_df = df_15m[df_15m.index.date == today_date]
    asia_df = today_df[(today_df.index.hour >= 3) & (today_df.index.hour < 10)]
    asia_high = float(asia_df['high'].max()) if not asia_df.empty else None
    asia_low = float(asia_df['low'].min()) if not asia_df.empty else None

    return {"PDH": pdh, "PDL": pdl, "ASIA_HIGH": asia_high, "ASIA_LOW": asia_low}

def check_liquidity_sweep(df_15m, levels, trend_dir, offset):
    """فحص سحب سيولة PDH/PDL أو مدى آسيا خلال آخر 12 شمعة (3 ساعات)"""
    recent = df_15m.tail(12)
    current_close = float(recent['close'].iloc[-1])
    recent_high = float(recent['high'].max())
    recent_low = float(recent['low'].min())

    swept = []
    if trend_dir == 1:
        if recent_low < levels["PDL"] and current_close > levels["PDL"]:
            swept.append(f"قاع أمس PDL (${levels['PDL'] + offset:.2f})")
        if levels["ASIA_LOW"] and recent_low < levels["ASIA_LOW"] and current_close > levels["ASIA_LOW"]:
            swept.append(f"قاع آسيا (${levels['ASIA_LOW'] + offset:.2f})")
    else:
        if recent_high > levels["PDH"] and current_close < levels["PDH"]:
            swept.append(f"قمة أمس PDH (${levels['PDH'] + offset:.2f})")
        if levels["ASIA_HIGH"] and recent_high > levels["ASIA_HIGH"] and current_close < levels["ASIA_HIGH"]:
            swept.append(f"قمة آسيا (${levels['ASIA_HIGH'] + offset:.2f})")

    return (len(swept) > 0), (" + ".join(swept) if swept else "لا يوجد")

def generate_chart(df_15m, ob_top, ob_bottom, fvg_top, fvg_bottom, levels, trend_dir, offset):
    plot_df = df_15m.tail(75).copy()
    # تعديل أسعار الشموع والخطوط لتطابق سعر السبوت XAUUSD على الشارت
    for col in ['open', 'high', 'low', 'close']:
        plot_df[col] = plot_df[col] + offset

    lines = [ob_top + offset, ob_bottom + offset, levels["PDH"] + offset, levels["PDL"] + offset]
    ob_color = 'green' if trend_dir == 1 else 'red'
    colors = [ob_color, ob_color, 'orange', 'orange']

    if levels["ASIA_HIGH"] and levels["ASIA_LOW"]:
        lines.extend([levels["ASIA_HIGH"] + offset, levels["ASIA_LOW"] + offset])
        colors.extend(['purple', 'purple'])

    if fvg_top is not None and fvg_bottom is not None:
        lines.extend([fvg_top + offset, fvg_bottom + offset])
        colors.extend(['dodgerblue', 'dodgerblue'])

    chart_file = "gold_pro_chart.png"
    mpf.plot(
        plot_df,
        type='candle',
        style='charles',
        title='XAUUSD (Spot Adjusted) - Pro Scalping SMC + AI',
        ylabel='Spot Price ($)',
        hlines=dict(hlines=lines, colors=colors, linestyle='--', linewidths=1.3),
        savefig=chart_file
    )
    return chart_file

def scan_market():
    global last_sent_signal_id, last_heartbeat_date
    baghdad_tz = pytz.timezone('Asia/Baghdad')
    now_baghdad = datetime.now(baghdad_tz)
    current_time = now_baghdad.strftime("%Y-%m-%d %H:%M")

    # 1. عطلة نهاية الأسبوع
    if now_baghdad.weekday() in [5, 6]:
        print(f"\n[{current_time} بغداد] السوق مغلق (عطلة نهاية الأسبوع).")
        return

    # 2. فلتر ساعات السيولة (Killzones: من 10 صباحاً حتى 11 ليلاً بتوقيت بغداد)
    if not (10 <= now_baghdad.hour <= 23):
        print(f"\n[{current_time} بغداد] خارج ساعات ذروة السيولة (انتظار افتتاح لندن الساعة 10:00 ص).")
        return

    print(f"\n[{current_time} بغداد] جاري المسح الشامل للذهب...")

    # 3. جلب البيانات وحساب الاتجاه العام (1H EMA50)
    df_1h = get_clean_data("GC=F", period="15d", interval="1h")
    df_1h['EMA50'] = df_1h['close'].ewm(span=50, adjust=False).mean()
    futures_price = float(df_1h['close'].iloc[-1])
    ema_1h = float(df_1h['EMA50'].iloc[-1])
    trend_dir = 1 if futures_price > ema_1h else -1
    htf_trend = "صاعد (شراء)" if trend_dir == 1 else "هابط (بيع)"

    # حساب الفارق مع سعر السبوت XAUUSD
    offset = get_spot_offset(futures_price)
    spot_price = futures_price + offset

    # 4. جلب بيانات 15 دقيقة وفحص التذبذب (ATR) والسيولة
    df_15m = get_clean_data("GC=F", period="7d", interval="15m")
    atr_15m = calculate_atr(df_15m)
    levels = get_liquidity_levels(df_15m, now_baghdad)
    if not levels:
        return

    # إرسال نبضة اطمئنان يومية الساعة 10 صباحاً مع مستويات اليوم
    today_str = now_baghdad.strftime("%Y-%m-%d")
    if now_baghdad.hour == 10 and last_heartbeat_date != today_str:
        asia_msg = f"${levels['ASIA_LOW'] + offset:.2f} - ${levels['ASIA_HIGH'] + offset:.2f}" if levels['ASIA_HIGH'] else "غير مكتمل"
        hb_report = (
            f"البوت نشط ويراقب جلسة لندن ونيويورك.\n"
            f"سعر XAUUSD الفوري: ${spot_price:.2f} ({htf_trend})\n"
            f"قمة/قاع أمس: PDH ${levels['PDH'] + offset:.2f} | PDL ${levels['PDL'] + offset:.2f}\n"
            f"مدى آسيا: {asia_msg}"
        )
        send_phone_alert(title="صباح الخير: خريطة سيولة الذهب اليوم", message=hb_report, priority="low", tags="sunrise,bell")
        last_heartbeat_date = today_str

    if atr_15m < MIN_ATR_VOLATILITY:
        print(f"-> السوق هادئ جداً حالياً (ATR = ${atr_15m:.2f})، بانتظار دخول السيولة.")
        return

    # 5. تحليل SMC (Order Blocks + FVG)
    df_smc = df_15m.reset_index(drop=True)
    swing_hl = smc.swing_highs_lows(df_smc, swing_length=4)
    ob_data = smc.ob(df_smc, swing_hl, close_mitigation=True)
    fvg_data = smc.fvg(df_smc, join_consecutive=True)

    df_15m['OB'] = ob_data['OB'].values
    df_15m['OB_Top'] = ob_data['Top'].values
    df_15m['OB_Bottom'] = ob_data['Bottom'].values
    df_15m['FVG'] = fvg_data['FVG'].values
    df_15m['FVG_Top'] = fvg_data['Top'].values
    df_15m['FVG_Bottom'] = fvg_data['Bottom'].values

    aligned_obs = df_15m[df_15m['OB'] == trend_dir].tail(2)
    aligned_fvgs = df_15m[df_15m['FVG'] == trend_dir].tail(2)

    if aligned_obs.empty:
        print("-> لا توجد منطقة Order Block صالحة حالياً.")
        return

    # 6. تقييم جودة الفرصة
    has_swept, sweep_info = check_liquidity_sweep(df_15m, levels, trend_dir, offset)
    has_fvg = not aligned_fvgs.empty

    if not has_swept and not has_fvg:
        print("-> توجد منطقة OB لكن بدون سحب سيولة أو FVG داعم، تم التجاهل.")
        return

    valid_setup = None
    for _, zone in aligned_obs.iloc[::-1].iterrows():
        ob_top = float(zone['OB_Top'])
        ob_bottom = float(zone['OB_Bottom'])
        zone_height = abs(ob_top - ob_bottom)

        if trend_dir == 1:
            entry_fut = ob_top
            if abs(futures_price - entry_fut) > 15.0:
                continue
            sl_fut = ob_bottom - max(zone_height * 0.15, 1.5)
            sl_distance = abs(entry_fut - sl_fut)
            entry = entry_fut + offset
            stop_loss = sl_fut + offset
            tp1 = entry + TP1_DOLLARS
            tp2 = entry + TP2_DOLLARS
            setup_type = "شراء (BUY LIMIT)"
        else:
            entry_fut = ob_bottom
            if abs(entry_fut - futures_price) > 15.0:
                continue
            sl_fut = ob_top + max(zone_height * 0.15, 1.5)
            sl_distance = abs(sl_fut - entry_fut)
            entry = entry_fut + offset
            stop_loss = sl_fut + offset
            tp1 = entry - TP1_DOLLARS
            tp2 = entry - TP2_DOLLARS
            setup_type = "بيع (SELL LIMIT)"

        if sl_distance <= MAX_SL_DOLLARS:
            valid_setup = (setup_type, entry, stop_loss, tp1, tp2, sl_distance, ob_top, ob_bottom)
            break

    if not valid_setup:
        print("-> الفرص المتاحة بعيدة عن السعر أو وقف خسارتها يتجاوز $10.")
        return

    setup_type, entry, stop_loss, tp1, tp2, sl_distance, ob_top, ob_bottom = valid_setup
    actual_risk = round(sl_distance, 2)

    signal_id = f"{setup_type}_{round(entry, 1)}"
    if signal_id == last_sent_signal_id:
        print("-> تم إرسال هذه الفرصة مسبقاً.")
        return

    if has_swept:
        quality_tag = "🔥 صفقة ذهبية (A+ سحب سيولة)"
        alert_priority = "urgent"
        alert_tags = "fire,rotating_light,moneybag"
    else:
        quality_tag = "✅ فرصة مضاربة (A دعم FVG)"
        alert_priority = "high"
        alert_tags = "chart_with_upwards_trend,moneybag"

    # 7. فحص الأخبار عبر Gemini
    is_news_safe, news_summary = check_news_with_gemini(setup_type, spot_price, quality_tag)
    if not is_news_safe:
        print(f"-> تم إلغاء الإشارة بسبب خبر عاجل: {news_summary}")
        last_sent_signal_id = signal_id
        return

    # 8. توليد الشارت وإرسال التقرير المتكامل بأسعار XAUUSD
    fvg_top = float(aligned_fvgs.iloc[-1]['FVG_Top']) if has_fvg else None
    fvg_bottom = float(aligned_fvgs.iloc[-1]['FVG_Bottom']) if has_fvg else None
    chart_file = generate_chart(df_15m, ob_top, ob_bottom, fvg_top, fvg_bottom, levels, trend_dir, offset)

    report = (
        f"{quality_tag}\n"
        f"نوع الأمر: {setup_type}\n"
        f"السيولة المسحوبة: {sweep_info}\n"
        f"--------------------\n"
        f"نقطة الدخول (XAUUSD): ${entry:.2f} (السعر الآن: ${spot_price:.2f})\n"
        f"وقف الخسارة (SL): ${stop_loss:.2f} (المخاطرة: ${actual_risk:.2f})\n"
        f"الهدف الأول (TP1): ${tp1:.2f} (+${TP1_DOLLARS:.0f} لتأمين الصفقة)\n"
        f"الهدف الثاني (TP2): ${tp2:.2f} (+${TP2_DOLLARS:.0f})\n"
        f"--------------------\n"
        f"PDH: ${levels['PDH'] + offset:.2f} | PDL: ${levels['PDL'] + offset:.2f}\n"
        f"الأخبار (Gemini):\n{news_summary}"
    )

    print("\n" + report + "\n")
    send_phone_alert(
        title=f"{quality_tag}: {setup_type}",
        message=report,
        chart_path=chart_file,
        priority=alert_priority,
        tags=alert_tags
    )
    last_sent_signal_id = signal_id

if __name__ == "__main__":
    print("==================================================")
    print("تم تشغيل النسخة الاحترافية لمساعد الذهب (XAUUSD Spot)")
    print("==================================================")
    
    while True:
        try:
            scan_market()
        except Exception as e:
            print(f"حدث خطأ مؤقت أثناء الفحص: {e}")
        
        time.sleep(CHECK_INTERVAL_MINUTES * 60)

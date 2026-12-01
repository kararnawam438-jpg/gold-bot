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
# 1. إعدادات الحساب، الإشعارات، والذكاء الاصطناعي
# ==========================================
ACCOUNT_BALANCE = 500.0          # رصيد الحساب بالدولار
RISK_PERCENT = 0.01              # نسبة المخاطرة 1% ($5.00 كحد أقصى)
MAX_RISK_DOLLARS = ACCOUNT_BALANCE * RISK_PERCENT
MIN_RR = 2.0                     # نسبة الربح إلى الخسارة (1:2)
NTFY_TOPIC = "gold-bot-9921"     # اسم قناتك في تطبيق ntfy بالهاتف
CHECK_INTERVAL_MINUTES = 15      # الفحص التلقائي كل 15 دقيقة

# ضع مفتاح Gemini API هنا بين علامتي التنصيص
GEMINI_API_KEY = "AQ.Ab8RN6JVjOO4YCR9sU_8gB9aHNxz2eN17--nD2fI1y8FaYjrzw"
# تهيئة عميل Gemini
ai_client = genai.Client(api_key=GEMINI_API_KEY)
last_sent_signal_id = None

def check_news_with_gemini(setup_type, current_price):
    """استخدام Gemini مع البحث المباشر لتقييم مخاطر الأخبار الاقتصادية والجيوسياسية"""
    if not GEMINI_API_KEY or "ضع_مفتاح" in GEMINI_API_KEY:
        return True, "تم تخطي فحص الأخبار (لم يتم إدخال مفتاح API بعد)."

    prompt = (
        f"أنت محلل مالي متخصص في الذهب (XAUUSD). السعر الحالي هو ${current_price:.2f} "
        f"وهناك إشارة فنية لفتح صفقة {setup_type}. "
        f"ابحث في أخبار اليوم عن أي بيانات اقتصادية أمريكية عالية التأثير (مثل التضخم CPI، الفائدة FOMC، الوظائف NFP) "
        f"أو تطورات جيوسياسية عاجلة قد تسبب تقلبات عنيفة أو تعاكس الصفقة خلال الساعات القادمة. "
        f"ابدأ إجابتك بكلمة واحدة فقط: 'مسموح' إذا كانت الأجواء آمنة للدخول، أو 'خطر' إذا كان هناك خبر وشيك أو معاكس يوجب الانتظار، "
        f"ثم اكتب سطراً واحداً فقط يشرح السبب بالعربية."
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
        is_safe = reply.startswith("مسموح")
        return is_safe, reply
    except Exception as e:
        return True, f"تعذر فحص الأخبار حالياً ({e})، سيتم الاعتماد على التحليل الفني."

def send_phone_alert(title, message, chart_path=None):
    """إرسال إشعار نصي مع صورة الشارت إلى تطبيق ntfy على الآيفون"""
    try:
        requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=message.encode('utf-8'),
            headers={
                "Title": title.encode('utf-8'),
                "Priority": "high",
                "Tags": "chart_with_upwards_trend,moneybag"
            },
            timeout=10
        )
        if chart_path:
            with open(chart_path, "rb") as img:
                requests.put(
                    f"https://ntfy.sh/{NTFY_TOPIC}",
                    data=img,
                    headers={"Filename": "gold_signal_chart.png"},
                    timeout=15
                )
        print(">>> تم إرسال الإشعار وصورة الشارت إلى هاتفك بنجاح!")
    except Exception as e:
        print(f"تعذر إرسال الإشعار للهاتف: {e}")

def check_trading_session():
    """فحص التوقيت الحالي بتوقيت بغداد (يعمل 24 ساعة طوال أيام التداول)"""
    baghdad_tz = pytz.timezone('Asia/Baghdad')
    now_baghdad = datetime.now(baghdad_tz)
    if now_baghdad.weekday() in [5, 6]:
        return False, now_baghdad.strftime("%Y-%m-%d %H:%M"), "عطلة نهاية الأسبوع (السوق مغلق)"

    return True, now_baghdad.strftime("%Y-%m-%d %H:%M"), "نشطة (24 ساعة)"

def get_clean_data(ticker, period, interval):
    df = yf.download(ticker, period=period, interval=interval, progress=False)
    df.columns = [col[0].lower() if isinstance(col, tuple) else col.lower() for col in df.columns]
    return df[['open', 'high', 'low', 'close', 'volume']].dropna()

def generate_chart(df_15m, ob_top, ob_bottom, fvg_top, fvg_bottom, trend_dir):
    plot_df = df_15m.tail(80).copy()
    lines = [ob_top, ob_bottom]
    colors = ['green' if trend_dir == 1 else 'red'] * 2

    if fvg_top is not None and fvg_bottom is not None:
        lines.extend([fvg_top, fvg_bottom])
        colors.extend(['blue', 'blue'])

    chart_file = "gold_ob_chart.png"
    mpf.plot(
        plot_df,
        type='candle',
        style='charles',
        title='Gold (XAU) - 15m AI + SMC Signal',
        ylabel='Price ($)',
        hlines=dict(hlines=lines, colors=colors, linestyle='--', linewidths=1.5),
        savefig=chart_file
    )
    return chart_file

def scan_market():
    global last_sent_signal_id
    in_session, current_time, session_status = check_trading_session()
    print(f"\n[{current_time} بغداد] فحص السوق... | الحالة: {session_status}")

    if not in_session:
        print("-> تم تخطي البحث لأن السوق خارج جلسات لندن/نيويورك.")
        return

    # 1. تحليل الاتجاه العام (4H)
    df_4h = get_clean_data("GC=F", period="60d", interval="1h")
    df_4h = df_4h.resample('4h').agg({
        'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'
    }).dropna()
    
    df_4h['EMA50'] = df_4h['close'].ewm(span=50, adjust=False).mean()
    current_price = df_4h['close'].iloc[-1]
    ema_4h = df_4h['EMA50'].iloc[-1]
    
    trend_dir = 1 if current_price > ema_4h else -1
    htf_trend = "صاعد (شراء فقط)" if trend_dir == 1 else "هابط (بيع فقط)"

    # 2. تحليل مناطق الدخول (15m)
    df_15m = get_clean_data("GC=F", period="15d", interval="15m")
    df_smc = df_15m.reset_index(drop=True)
    
    swing_hl = smc.swing_highs_lows(df_smc, swing_length=7)
    ob_data = smc.ob(df_smc, swing_hl, close_mitigation=True)
    fvg_data = smc.fvg(df_smc, join_consecutive=True)
    
    df_15m['OB'] = ob_data['OB'].values
    df_15m['OB_Top'] = ob_data['Top'].values
    df_15m['OB_Bottom'] = ob_data['Bottom'].values
    df_15m['FVG'] = fvg_data['FVG'].values
    df_15m['FVG_Top'] = fvg_data['Top'].values
    df_15m['FVG_Bottom'] = fvg_data['Bottom'].values

    aligned_obs = df_15m[df_15m['OB'] == trend_dir].tail(1)
    aligned_fvgs = df_15m[df_15m['FVG'] == trend_dir].tail(1)

    if aligned_obs.empty:
        print("-> لا توجد منطقة Order Block متوافقة حالياً.")
        return

    zone = aligned_obs.iloc[0]
    ob_top = float(zone['OB_Top'])
    ob_bottom = float(zone['OB_Bottom'])
    zone_height = abs(ob_top - ob_bottom)

    # 3. حساب المخاطرة وتطبيق فلتر الحماية ($5 كحد أقصى)
    if trend_dir == 1:
        entry = ob_top
        stop_loss = ob_bottom - (zone_height * 0.2)
        sl_distance = abs(entry - stop_loss)
        take_profit = entry + (sl_distance * MIN_RR)
        setup_type = "شراء (BUY LIMIT)"
    else:
        entry = ob_bottom
        stop_loss = ob_top + (zone_height * 0.2)
        sl_distance = abs(stop_loss - entry)
        take_profit = entry - (sl_distance * MIN_RR)
        setup_type = "بيع (SELL LIMIT)"

    actual_risk = round(sl_distance, 2)

    if actual_risk > MAX_RISK_DOLLARS:
        print(f"-> تم استبعاد الفرصة ({setup_type} عند ${entry:.2f}) لأن وقف الخسارة (${actual_risk}) يتجاوز حد الأمان (${MAX_RISK_DOLLARS}).")
        return

    # 4. التأكد من عدم تكرار التنبيه
    signal_id = f"{setup_type}_{round(entry, 2)}_{round(stop_loss, 2)}"
    if signal_id == last_sent_signal_id:
        print("-> الفرصة الصالحة تم فحصها مسبقاً، بانتظار فرصة جديدة...")
        return

    # 5. استشارة Gemini لفلترة الأخبار الاقتصادية والسياسية
    print("-> تم رصد فرصة فنية صالحة! جاري استشارة Gemini لفحص الأخبار...")
    is_news_safe, news_summary = check_news_with_gemini(setup_type, current_price)
    print(f"-> رأي Gemini في الأخبار: {news_summary}")

    if not is_news_safe:
        print("-> تم إلغاء الإشارة بسبب وجود أخبار خطرة أو معاكسة.")
        last_sent_signal_id = signal_id
        return

    # 6. تجهيز الرسم وإرسال التنبيه لهاتفك
    fvg_top = float(aligned_fvgs.iloc[0]['FVG_Top']) if not aligned_fvgs.empty else None
    fvg_bottom = float(aligned_fvgs.iloc[0]['FVG_Bottom']) if not aligned_fvgs.empty else None
    chart_file = generate_chart(df_15m, ob_top, ob_bottom, fvg_top, fvg_bottom, trend_dir)

    report = (
        f"نوع الأمر: {setup_type}\n"
        f"الاتجاه العام (4H): {htf_trend}\n"
        f"--------------------\n"
        f"نقطة الدخول (Entry): ${entry:.2f}\n"
        f"وقف الخسارة (SL): ${stop_loss:.2f} (مسافة ${sl_distance:.2f})\n"
        f"الهدف (TP 1:2): ${take_profit:.2f}\n"
        f"اللوت: 0.01 لوت (المخاطرة: ${actual_risk:.2f})\n"
        f"--------------------\n"
        f"تحليل الأخبار (Gemini):\n{news_summary}"
    )

    print("\n" + report + "\n")
    send_phone_alert(title=f"فرصة ذهب مؤكدة: {setup_type}", message=report, chart_path=chart_file)
    last_sent_signal_id = signal_id

if __name__ == "__main__":
    print("==================================================")
    print("تم تشغيل مساعد الذهب الذكي (SMC + إدارة مخاطر + Gemini News)")
    print("==================================================")
    
    while True:
        try:
            scan_market()
        except Exception as e:
            print(f"حدث خطأ مؤقت أثناء الفحص: {e}")
        
        time.sleep(CHECK_INTERVAL_MINUTES * 60)
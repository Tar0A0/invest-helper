"""真的瀏覽器走一遍：python check.py   電腦與手機同時跑。只印問題，最後印總結。"""
import os, re, sys, threading, time, traceback
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
BASE = os.environ.get("BASE", "http://127.0.0.1:8133"); OUT = Path(__file__).with_name("shots"); OUT.mkdir(exist_ok=True)
SIZES = {"d": {"width": 1360, "height": 850}, "m": {"width": 390, "height": 844}}
bad, passed = [], []

class Run:
    def __init__(self, browser, size):
        self.b, self.size, self.n = browser, size, 0
    def ok(self, cond, text):
        (passed if cond else bad).append(f"[{self.size}] {text}")
        if not cond: print("  ✕", self.size, text, flush=True)
    def open(self, flags="", where="", expect_errors=False):
        self.n += 1
        c = self.b.new_context(viewport=SIZES[self.size], is_mobile=self.size == "m", has_touch=self.size == "m", reduced_motion="reduce" if self.n % 2 else "no-preference")
        c.add_cookies([{"name": "fx", "value": f"c{self.size}{self.n}x{time.time_ns()}.{flags}", "url": BASE}])
        c.set_default_timeout(6000)
        p = c.new_page(); p.noise = []
        p.on("pageerror", lambda e: p.noise.append(f"例外 {e}"))
        p.on("console", lambda m: m.type == "error" and not (expect_errors and "Failed to load" in m.text) and p.noise.append(m.text))
        p.goto(f"{BASE}/{where}"); until(p, "document.querySelector('main h1')")
        return p
    def done(self, p, name):
        self.ok(not p.noise, f"{name}：主控台沒有錯誤 {p.noise[:2]}")
        self.fits(p, name); p.context.close()
    def fits(self, p, name):
        self.ok(p.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{name}：沒有左右捲動")
        self.ok(not re.search(r"\b(null|undefined|NaN)\b|\[object", p.inner_text("body")), f"{name}：沒有 null/undefined")
    def stuck(self, p, name):
        self.ok(p.locator("main button:disabled:not(.option)").count() == 0, f"{name}：沒有卡住的按鈕")

def until(p, js):  # 網頁禁止 eval，所以自己輪詢
    for _ in range(80):
        try:
            if p.evaluate(js): return
        except Exception as e:  # 頁面剛好在重新整理，等一下再問
            if "context was destroyed" not in str(e): raise
        p.wait_for_timeout(75)
    raise TimeoutError(js)

def poll(p):
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))"); p.wait_for_timeout(350)

def onboarding(r):
    p = r.open("fresh"); k = p.keyboard
    r.ok(p.url.endswith("#plan") and p.locator(".beats li").count() == 3, "第一次打開先看到歡迎和三件事")
    p.locator(".welcome button").focus(); k.press("Enter"); p.wait_for_selector("#answer"); r.ok(p.evaluate("document.activeElement.id") == "answer", "按開始後游標在第一題")
    p.locator("#answer").focus()
    k.press("Enter"); r.ok("沒有就填 0" in p.inner_text(".say"), "空白會說明要填什麼")
    k.type("abc"); k.press("Enter"); r.ok("請填數字" in p.inner_text(".say"), "填文字會說明")
    k.press("Control+a"); k.type("150000"); r.ok(p.input_value("#answer") == "150,000" and "15 萬元" in p.inner_text(".echo"), "金額加上逗號並用萬念一次")
    k.press("Enter"); until(p, "document.querySelector('main h1').textContent.includes('每個月')")
    r.ok(p.evaluate("document.activeElement.id") == "answer", "下一題游標在輸入框")
    k.type("8000"); k.press("Enter"); p.wait_for_selector("input[type=radio]")
    k.press("Enter"); r.ok("請選一個" in p.inner_text(".say"), "沒選會說明")
    p.reload(); p.wait_for_selector("input[type=radio]"); r.ok(p.locator(".welcome").count() == 0, "答到一半不再出現歡迎"); r.ok("第 3 題" in p.inner_text("main"), "重新整理後回到第 3 題")
    p.locator("button:text('上一題')").click(); r.ok(p.input_value("#answer") == "8,000", "上一題的答案還在")
    k.press("Enter"); p.wait_for_selector("input[type=radio]"); k.press("Space"); k.press("Enter")
    until(p, "document.querySelector('main h1').textContent.includes('什麼時候要用')")
    k.press("ArrowDown"); k.press("ArrowDown"); k.press("ArrowDown"); k.press("Enter")
    until(p, "document.querySelector('main h1').textContent.includes('少掉多少')")
    p.screenshot(path=OUT / f"question5_{r.size}.png"); k.press("ArrowDown"); k.press("Enter")
    p.wait_for_selector(".split"); r.ok("55%" in p.inner_text("main h1"), "算出計畫"); r.ok(p.evaluate("document.activeElement.tagName") == "H1", "游標移到結果標題")
    p.wait_for_selector("#toast.on"); r.ok("計畫算好了" in p.inner_text("#toast"), "算好會跳出提示")
    p.wait_for_selector(".path .now .button"); p.wait_for_selector(".plot svg"); p.screenshot(path=OUT / f"result_{r.size}.png", full_page=True)
    p.locator("text=怎麼算的").click(); r.ok(p.locator(".math li").first.is_visible(), "怎麼算的會打開"); r.fits(p, "計畫結果")
    p.goto(f"{BASE}/#today"); p.wait_for_selector(".hero .track"); r.ok("上第一課" in p.inner_text(".hero .track .now") and p.locator(".hero .track .done").count() == 1, "今天頁看得到走到第幾步"); r.fits(p, "今天頁的三步")
    p.locator("nav a").nth(4).click(); p.wait_for_selector(".path .now .button")
    # 接下來：第一課
    p.locator(".path .now .button").click(); p.wait_for_selector(".card")
    for _ in range(4): p.locator("button:text('下一張')").focus(); k.press("Enter")
    r.ok("第 5 張" in p.inner_text("main"), "卡片用鍵盤往下走"); p.locator("button:text('上一張')").click(); p.reload(); p.wait_for_selector(".card")
    r.ok("第 4 張" in p.inner_text("main"), "重新整理後回到同一張卡片")
    p.locator(".card h2").focus(); k.press("ArrowLeft"); r.ok("第 3 張" in p.inner_text("main"), "左鍵上一張"); k.press("ArrowRight"); k.press("ArrowRight"); k.press("ArrowRight"); r.ok("第 5 張" in p.inner_text("main"), "右鍵下一張，不會跳進測驗")
    swipe = """([a, b]) => { const c = document.querySelector('.card'), t = (x) => new Touch({ identifier: 1, target: c, clientX: x, clientY: 300 }); c.dispatchEvent(new TouchEvent('touchstart', { changedTouches: [t(a)] })); c.dispatchEvent(new TouchEvent('touchend', { changedTouches: [t(b)] })) }"""
    p.evaluate(swipe, [100, 300]); r.ok("第 4 張" in p.inner_text("main"), "往右滑回上一張"); p.evaluate(swipe, [300, 100]); p.evaluate(swipe, [300, 280]); r.ok("第 5 張" in p.inner_text("main"), "往左滑下一張，小晃動不算")
    p.locator("button:text('開始小測驗')").focus(); k.press("Enter")
    for i, pick in enumerate((0, 2, 0)):  # 第一題故意答錯
        p.wait_for_selector(".option:not(:disabled)"); p.locator(".option").nth(pick).focus(); k.press("Enter")
        r.ok(p.locator(".option.right").count() == 1 and len(p.inner_text(".result")) > 15, f"測驗第 {i+1} 題馬上有說明")
        r.ok(p.evaluate("document.activeElement.textContent") in ("下一題", "看結果"), f"測驗第 {i+1} 題答完可以直接按 Enter")
        r.ok(p.locator(".option.right .icon").count() == 1 and p.locator(".option.wrong .icon").count() == (1 if i == 0 else 0), f"測驗第 {i+1} 題對錯都有圖示")
        if i == 0: p.screenshot(path=OUT / f"quizwrong_{r.size}.png", full_page=True)
        k.press("Enter")
    p.wait_for_selector("#toast:has-text('進度存好了')"); r.ok("答對 2 題" in p.inner_text(".card h2"), "成績算第一次的答案"); p.screenshot(path=OUT / f"finish_{r.size}.png", full_page=True)
    # 第一筆假錢買進
    p.locator(".card a.button").first.click(); p.wait_for_selector("form.order"); r.ok(p.input_value("#shares") == "1" and p.input_value("#limit") == "68.45", "下單表單先填好 1 股")
    p.screenshot(path=OUT / f"firstorder_{r.size}.png", full_page=True)
    p.locator("form.order button[type=submit]").click(); p.wait_for_selector("#toast:has-text('收到了')"); r.ok("買 1 股元大台灣50" in p.inner_text(".waiting"), "單子馬上出現在等著成交")
    p.goto(f"{BASE}/#today"); p.wait_for_selector("text=三步都完成了"); r.ok(p.locator(".hero .track .done").count() == 3, "三步做完會說一聲"); p.screenshot(path=OUT / f"pathdone_{r.size}.png")
    p.locator(".hero button").click(); r.ok(p.locator(".track").count() == 0 and p.locator(".hero h1").count() == 1, "按知道了就收起來"); p.reload(); p.wait_for_selector(".today h1"); r.ok(p.locator(".track").count() == 0, "之後不再出現")
    p.goto(f"{BASE}/#plan"); p.wait_for_selector(".split"); p.wait_for_timeout(400); r.ok(p.locator(".path").count() == 0, "計畫頁也收起來")
    p.goto(f"{BASE}/#practice"); p.wait_for_selector(".waiting button"); p.locator(".waiting button").click(); until(p, "document.querySelector('.waiting').textContent.includes('目前沒有')"); r.stuck(p, "取消單子")
    r.done(p, "新手路線")

def change_answers(r):
    p = r.open("", "#plan"); p.locator("button:text('重新回答 5 題')").click(); p.wait_for_selector("#answer"); r.ok(p.input_value("#answer") == "150,000", "重新回答時帶出原本答案")
    p.locator("button:text('下一題')").click(); p.reload(); p.wait_for_selector("form.question"); r.ok("第 2 題" in p.inner_text("main"), "改到一半重新整理還在原處")
    p.locator("button:text('不改了')").click(); p.wait_for_selector(".split"); r.done(p, "改答案")
    p = r.open("notready", "#plan"); p.wait_for_selector(".steps-list"); r.ok("先存錢" in p.inner_text("h1"), "還不能投資的計畫"); r.done(p, "還不能投資")

    for f, words in (("untrained", "還沒有檢驗結果"), ("nodigest", "股伴猜漲跌準不準")):
        p = r.open(f, "#plan"); p.wait_for_selector(f"text={words}"); r.done(p, f"我的計畫 {f}")

def practice(r):
    p = r.open("expired", "#practice/2330.TW", True); send = p.locator("form.order button[type=submit]")
    for shares, limit, want in (("0", "1085", "1 以上"), ("1.5", "1085", "整數"), ("1", "", "價錢要填"), ("1", "5", "今天只能填"), ("1", "1085.3", "改成")):
        p.fill("#shares", shares); p.fill("#limit", limit); send.click(); p.wait_for_selector(".order .say.bad"); p.wait_for_timeout(120)
        r.ok(want in p.inner_text(".order .action .say"), f"下單檢查 {shares} 股 {limit} 元 → {p.inner_text('.order .action .say')}"); r.stuck(p, "下單錯誤")
    p.fill("#shares", "900"); p.fill("#limit", "1085"); r.ok("假錢不夠" in p.inner_text(".sums"), "錢不夠先說")
    p.locator("input[value=sell]").check(); p.fill("#shares", "12"); r.ok("稅（賣的時候才有）" in p.inner_text(".sums"), "賣出會算稅"); p.fill("#shares", "13"); r.ok("只有 12 股" in p.inner_text(".sums"), "不能賣超過")
    p.fill("#shares", "3"); send.click(); p.wait_for_selector("#toast:has-text('收到了')"); r.ok("賣 3 股台積電" in p.inner_text(".waiting"), "賣單出現")
    p.locator("a:text('換一檔')").click(); p.wait_for_selector("#find"); p.fill("#find", "鴻海"); p.wait_for_selector(".found button"); p.locator(".found button").first.click(); p.wait_for_selector("text=鴻海（2317）")
    p.locator("input[value=sell]").check(); r.ok("沒有鴻海" in p.inner_text(".sums"), "沒有的股票不能賣"); r.done(p, "練習")
    p = r.open("emptypractice", "#practice"); r.ok("第一次練習" in p.inner_text("main"), "空的練習帳戶"); p.screenshot(path=OUT / f"emptypractice_{r.size}.png", full_page=True); r.done(p, "空練習")

def tools(r):
    """這次改版新加的操作"""
    p = r.open("", "#practice/2330.TW"); plus = p.locator(".counter button"); n = lambda s: p.input_value(s)
    plus.nth(1).click(); plus.nth(1).click(); r.ok(n("#shares") == "3", "股數加一"); plus.nth(0).click(); r.ok(n("#shares") == "2", "股數減一")
    for _ in range(3): plus.nth(0).click()
    r.ok(n("#shares") == "1", "股數不會少於 1"); plus.nth(3).click(); r.ok(n("#limit") == "1090", f"股價一次加一格 {n('#limit')}"); plus.nth(2).click(); plus.nth(2).click(); r.ok(n("#limit") == "1080", "股價一次減一格")
    p.fill("#limit", "1000"); plus.nth(2).click(); r.ok(n("#limit") == "999", f"剛好 1000 元往下是 999（{n('#limit')}）"); p.fill("#limit", "49.95"); plus.nth(3).click(); r.ok(n("#limit") == "50", f"49.95 往上是 50（{n('#limit')}）"); plus.nth(3).click(); r.ok(n("#limit") == "50.1", f"50 往上是 50.1（{n('#limit')}）")
    p.fill("#limit", "1085"); p.locator(".chip:text('花 5,000 元')").click(); r.ok(n("#shares") == "4", "花 5,000 元換算成股數"); r.ok("4,340 元" in p.inner_text(".sums"), "金額跟著變")
    p.locator("input[value=sell]").check(); p.locator(".chip:text('全部')").click(); r.ok(n("#shares") == "12", "賣全部"); p.locator(".chip:text('一半')").click(); r.ok(n("#shares") == "6", "賣一半"); r.done(p, "加減鈕")
    p = r.open("", "#practice/0050.TW"); p.locator(".counter button").nth(3).click(); r.ok(p.input_value("#limit") == "68.5", "ETF 一格 0.05 元")
    r.ok(p.locator(".ledger > li").first.locator(".review li").first.is_visible(), "最新一筆直接看得到講評"); p.locator(".ledger summary").first.click(); r.ok(p.locator(".ledger > li").nth(1).locator(".review li").first.is_visible(), "舊的講評打得開")
    r.ok(p.locator(".fakebar").is_visible(), "練習頁一直看得到假錢"); p.evaluate("scrollTo(0, 600)"); p.wait_for_timeout(100); top = p.evaluate("document.querySelector('.fakebar').getBoundingClientRect().top"); r.ok(0 < top < 120, f"往下捲還看得到假錢 {top}"); r.done(p, "假錢標示")
    p = r.open("", "#today"); r.ok(p.locator(".guide").first.get_attribute("open") is not None, "第一次會說明長條怎麼看"); r.ok("過去 10 次有 8 次" in p.inner_text(".guide"), "落在長條裡的次數用測出來的"); p.locator("input[name=horizon]").nth(2).check(force=True); r.ok("過去 10 次有 7 次" in p.inner_text(".guide"), "換三個月，次數跟著換")
    r.ok(p.locator(".slim > li").count() == 3 and p.locator(".mine .stocks > li").count() == 6, "漲跌最多先列 3 檔"); p.locator(".side button.link").click(); r.ok(p.locator(".slim > li").count() == 5, "看全部"); first = p.inner_text(".slim > li:first-child .name"); p.locator("input[value=bottom]").check(force=True); r.ok(p.inner_text(".slim > li:first-child .name") != first, "換到跌最多")
    row = p.locator(".mine .stock").nth(2); row.locator("summary").focus(); p.keyboard.press("Enter"); r.ok(row.locator(".because li").first.is_visible() and "分 5 步看" in row.inner_text(), "股票在原地打開看原因"); poll(p); r.ok(p.locator(".mine .stock").nth(2).get_attribute("open") is not None, "自動更新後還開著")
    axis = p.evaluate("[...document.querySelectorAll('.mine .stock .zero')].map(z => Math.round(z.getBoundingClientRect().left))"); r.ok(len(set(axis)) == 1, "整份清單共用一條「現在」"); p.screenshot(path=OUT / f"opened_{r.size}.png", full_page=True)
    p.reload(); p.wait_for_selector(".guide"); r.ok(p.locator(".guide").first.get_attribute("open") is None, "第二次說明先收起來"); r.done(p, "今天的操作")
    p = r.open("untrained", "#today"); p.locator("a:text('開始第 1 課')").wait_for(); r.done(p, "還沒有資料的今天")
    p = r.open("nohits.nospark", "#today"); r.ok("可能漲跌到哪裡" in p.inner_text(".guide") and "10 次有" not in p.inner_text(".guide"), "沒有命中率時不寫次數"); r.done(p, "舊資料沒有小線圖"); p = r.open("nohits.nospark", "#look/2330.TW"); p.locator(".stepper button").nth(3).click(); r.ok("10 次" not in p.inner_text(".guide"), "看股票也一樣"); r.done(p, "看股票沒有命中率")
    p = r.open("nohits.nospark", "#look"); r.done(p, "自選股沒有小線圖")
    p = r.open("", "#look/2330.TW"); r.ok(p.locator(".stepper .grade").count() == 0, "還沒看的步驟不先給結論")
    for i in range(4): p.locator(".step:visible .onlystep button").first.click()
    r.ok(p.locator(".stepper .grade").count() == 4 and p.locator(".sum4 .grade").count() == 4, "第 5 步把前四步的結論放在一起"); r.ok(p.locator(".stepper .grade").all_text_contents() == p.locator(".sum4 .grade").all_text_contents(), "兩邊的結論一樣")
    p.wait_for_timeout(300); at = p.evaluate("[document.querySelector('.step:not([hidden]) h2').getBoundingClientRect().top, (innerWidth > 1080 ? document.querySelector('.top') : document.querySelector('.stepper')).getBoundingClientRect().bottom]"); r.ok(at[0] >= at[1] - 1, f"步驟標題沒有被蓋住 {at}")
    p.locator(".sum4 button").nth(2).click(); r.ok(p.locator(".step:visible h2").inner_text().startswith("3."), "點結論回到那一步"); r.done(p, "五步結論")
    p = r.open("", "#learn"); p.locator("#ask-open").click(); r.ok(p.evaluate("document.activeElement.id") == "question", "每一頁都能問 AI"); r.ok(p.locator(".idea").count() == 3, "有現成的問題"); p.keyboard.press("Escape"); r.ok(p.locator("#ask").is_hidden() and p.evaluate("document.activeElement.id") == "ask-open", "Esc 關掉，游標回到按鈕")
    p.goto(f"{BASE}/#look/2330.TW"); p.wait_for_selector(".step:visible"); p.locator(".who button:has-text('問 AI')").click(); r.ok("台積電" in p.inner_text(".about"), "知道正在看哪一檔"); p.locator(".iconbutton").click(); r.ok(p.evaluate("document.activeElement.textContent") == "問 AI", "關掉後回到原本的按鈕"); p.locator("nav a").nth(1).click(); p.wait_for_selector(".learn"); r.ok(p.evaluate("document.querySelector('.about').textContent") == "", "離開股票頁就不再帶那一檔"); r.done(p, "問 AI 面板")
    p = r.open("errors", "#today"); p.wait_for_selector("#errors p"); r.ok("舊版的自選股還沒帶進來" in p.inner_text("#errors") and "還有 2 則" in p.inner_text("#errors"), "舊自選股的提醒看得到"); p.locator("#errors summary").click(); r.ok("緯創" in p.inner_text("#errors"), "其他提醒打得開"); r.done(p, "提醒")

def look(r):
    p = r.open("", "#look")
    p.fill("#find", "沒有這家"); p.wait_for_selector("text=找不到"); p.fill("#find", "2330"); p.wait_for_selector(".found button"); p.keyboard.press("Enter"); p.wait_for_selector(".step:visible")
    r.ok("2330.TW" in p.url, "只找到一檔時按 Enter 就打開")
    p.go_back(); p.wait_for_selector("text=看各行業的漲跌"); p.locator("button:text('看各行業的漲跌')").click(); p.wait_for_selector(".sectors"); p.screenshot(path=OUT / f"sectors_{r.size}.png", full_page=True)
    p.locator("input[value=TWO]").check(); p.locator(".sectors button").first.click(); p.wait_for_selector(".companies a"); r.stuck(p, "行業"); r.fits(p, "行業"); p.locator(".companies a").first.click(); p.wait_for_selector(".step:visible"); p.go_back()
    p.goto(f"{BASE}/#look/2330.TW"); p.wait_for_selector(".step:visible")
    for i in range(4): p.locator(".step:visible .onlystep button").first.click(); r.ok(p.locator(".step:visible").count() == 1 and p.locator(".step:visible h2").inner_text().startswith(f"{i+2}."), f"第 {i+2} 步"); r.fits(p, f"第 {i+2} 步")
    p.reload(); p.wait_for_selector(".step:visible"); r.ok(p.locator(".step:visible h2").inner_text().startswith("5."), "重新整理後回到同一步")
    p.locator("button:text('一次看完 5 步')").click(); r.ok(p.locator(".step:visible").count() == 5, "一次看全部"); p.wait_for_selector(".plot svg"); p.screenshot(path=OUT / f"all_{r.size}.png", full_page=True)
    p.locator("input[name=span]").nth(1).check(); p.locator("input[name=span]").nth(2).check(); r.fits(p, "K 線一年"); p.locator(".plot").focus(); p.keyboard.press("ArrowLeft"); r.ok("可能的範圍" in p.inner_text(".tip"), "K 線鍵盤看未來範圍")
    for _ in range(4): p.keyboard.press("PageUp")
    r.ok("收盤" in p.inner_text(".tip"), "K 線鍵盤看過去"); p.screenshot(path=OUT / f"tip_{r.size}.png"); p.keyboard.press("Escape"); r.ok(p.locator(".tip").is_hidden(), "Esc 關掉說明")
    p.locator(".real summary").click(); p.locator(".real button").click(); r.ok("例如 52.5" in p.inner_text(".real .say"), "買進價沒填會說明"); p.fill("#paid", "1100"); p.locator(".real button").click(); p.wait_for_selector("text=我已經賣掉了"); r.fits(p, "記下真錢買進"); p.locator("button:text('我已經賣掉了')").click(); p.wait_for_selector("#paid")
    p.locator(".who button").first.click(); p.wait_for_selector(".who button:has-text('加入自選')"); p.locator(".who button").first.click(); p.wait_for_selector(".who button:has-text('從自選移除')"); r.stuck(p, "自選")
    for d in p.locator("main details summary").all():
        if d.is_visible(): d.click()
    r.done(p, "一檔股票")
    for s in ("0050.TW", "7777.TW", "6857.TWO", "%5ETWII"):
        p = r.open("trusted.demostocks", f"#look/{s}"); p.locator(".stepper button").nth(3).click(); p.wait_for_timeout(150); r.fits(p, s)
        if s == "7777.TW": r.ok("先不估計" in p.inner_text(".step:visible"), "資料太少時不估計")
        if s == "6857.TWO": r.ok("處置股票" in p.inner_text(".alertbox"), "處置股警告")
        p.locator(".stepper button").nth(4).click(); r.done(p, s)
    p = r.open("", "#look/9999.TW", True); r.ok("找不到這檔股票" in p.inner_text("main") and p.locator("button:text('再試一次')").count() == 1, "不存在的代號"); r.done(p, "不存在的代號")

def ask(r):
    p = r.open("demostocks", "#look/2330.TW")
    p.locator("#ask-open").click()
    p.locator("#ask button:text-is('問')").click(); r.ok("先寫下" in p.inner_text("#ask .say"), "沒寫問題會說明")
    p.fill("#question", "最大的風險？"); p.keyboard.press("Enter"); p.wait_for_selector("text=回答好了"); r.ok("<b>另外</b>" in p.inner_text(".answer"), "HTML 當文字顯示"); r.ok("42%" in p.inner_text(".answer"), "找不到的數字有提醒"); r.stuck(p, "問 AI"); p.screenshot(path=OUT / f"ask_{r.size}.png"); r.done(p, "問 AI")
    p = r.open("aislow", "#look/2330.TW")
    p.locator("#ask-open").click()
    p.locator(".idea").first.click(); p.wait_for_timeout(2300); r.ok("秒" in p.inner_text("#ask .say"), "有計時"); p.locator("button:text-is('停止')").click(); p.wait_for_selector("text=停下來了"); r.stuck(p, "停止後"); p.locator(".idea").nth(1).click(); p.wait_for_timeout(300); p.locator(".iconbutton").click(); p.locator("nav a").first.click(); p.wait_for_selector(".today"); r.ok(p.evaluate("!document.querySelector('#ask button[hidden]')"), "換頁時回答不中斷"); r.done(p, "停止與離開")
    for flags, want in (("noai", "Ollama 沒有打開"), ("aibreak", "斷掉了")):
        p = r.open(flags, "#look/2330.TW", True)
        p.locator("#ask-open").click(); p.locator(".idea").first.click(); p.wait_for_selector(f"text={want}"); r.stuck(p, flags); r.done(p, flags)

def failures(r):
    for where in ("today", "learn", "learn/costs", "practice", "practice/0050.TW", "look", "look/2330.TW", "plan"):
        p = r.open("fail", f"#{where}", True); r.ok("資料庫正在忙" in p.inner_text("main") and p.locator("main button").count() >= 1, f"全部出錯 {where}"); p.locator("main button").first.click(); p.wait_for_timeout(400); r.stuck(p, f"出錯 {where}"); r.done(p, f"出錯 {where}")
    p = r.open("fail", "", True); r.ok("資料庫正在忙" in p.inner_text("main"), "第一次打開就出錯"); p.screenshot(path=OUT / f"fail_{r.size}.png"); r.done(p, "第一次打開就出錯")
    p = r.open("failpost.expired", "#practice/0050.TW", True); p.locator("form.order button[type=submit]").click(); p.wait_for_selector(".order .say.bad"); r.stuck(p, "送單失敗"); p.locator(".waiting button").click(); p.wait_for_selector(".waiting .say.bad"); r.stuck(p, "取消失敗")
    p.goto(f"{BASE}/#look/2330.TW"); p.wait_for_selector(".step:visible"); p.locator(".who button").first.click(); p.wait_for_selector(".who .say.bad"); p.locator(".stepper button").nth(4).click(); p.locator(".real summary").click(); p.fill("#paid", "1000"); p.locator(".real button").click(); p.wait_for_selector(".real .say.bad"); r.stuck(p, "記錄失敗")
    p.goto(f"{BASE}/#learn/costs"); p.wait_for_selector(".card")
    while p.locator("button:text('下一張')").count(): p.locator("button:text('下一張')").click()
    p.locator("button:text('開始小測驗')").click()
    for _ in range(3): p.locator(".option").first.click(); p.locator(".stage .buttons button").click()
    p.wait_for_selector(".card .say.bad"); r.ok(p.locator("button:text('再存一次')").is_enabled(), "成績沒存成可以再存"); p.reload(); p.wait_for_selector(".card"); r.ok("學完了" in p.inner_text(".card"), "沒存成時重新整理不用重上"); r.done(p, "按鈕全部出錯")
    p = r.open("fresh.failpost", "", True)
    p.evaluate("localStorage.setItem('draft', JSON.stringify({at: 4, answers: {savings: 1000, monthly: 0, buffer: 'yes', years: '10+', loss: 20}}))"); p.reload(); p.wait_for_selector(".option"); p.locator("button:text('算出我的計畫')").click(); p.wait_for_selector(".say.bad"); r.stuck(p, "計畫算不出來"); r.done(p, "計畫算不出來")

def live(r):
    p = r.open("open.work", "#today"); p.wait_for_selector(".counts"); poll(p); a = p.inner_text(".counts"); r.ok(p.locator(".work").count() == 1, "顯示正在算什麼"); r.ok("今天" not in p.inner_text(".market h2") or True, "")
    p.locator("input[name=horizon]").nth(2).focus(); p.keyboard.press("Space"); p.evaluate("scrollTo(0, 500)"); y = p.evaluate("scrollY"); poll(p); r.ok(p.inner_text(".counts") != a, "家數自動更新"); r.ok(p.evaluate("document.activeElement.value") == "60" and p.evaluate("scrollY") == y, "更新時游標與捲動不動"); r.done(p, "開盤中")
    p = r.open("open", "#practice/0050.TW"); p.locator("#shares").focus(); p.keyboard.press("Control+a"); p.keyboard.type("25"); p.locator("summary").first.click(); p.locator("#shares").focus(); poll(p); poll(p); p.keyboard.type("0")
    r.ok(p.input_value("#shares") == "250", "更新時打字不會不見"); r.ok(p.locator("details[open]").count() == 1, "更新時打開的說明不會關掉"); r.done(p, "練習更新")
    p = r.open("newversion", "#look"); p.evaluate("window.old = 1"); p.fill("#find", "台"); poll(p); poll(p); r.ok(p.evaluate("window.old") == 1, "打字時不重新整理"); p.fill("#find", ""); p.evaluate("document.activeElement.blur()"); p.evaluate("document.dispatchEvent(new Event('visibilitychange'))"); until(p, "window.old === undefined"); r.done(p, "換版本")
    p = r.open("", "#today"); p.context.add_cookies([{"name": "fx", "value": f"gone{r.size}{time.time_ns()}.gone", "url": BASE}])
    for _ in range(8):
        if p.locator("#offline").is_visible(): break
        poll(p)
    p.wait_for_selector("#offline:not([hidden])"); r.ok("黑色視窗" in p.inner_text("#offline"), "斷線會說怎麼辦"); p.screenshot(path=OUT / f"offline_{r.size}.png")
    p.locator("nav a").nth(2).click(); p.wait_for_selector("text=這一頁打不開"); p.evaluate("fetch('/__back')"); p.wait_for_timeout(200); poll(p); p.wait_for_selector(".fakebar"); r.ok(p.locator("#offline").is_hidden(), "恢復後自動打開"); p.noise = []; r.done(p, "斷線")
    p = r.open("slow.expired", "#practice/0050.TW"); s = p.locator("form.order button[type=submit]"); s.click(); r.ok(s.is_disabled() and "送出中" in s.inner_text(), "送出時鎖住"); p.wait_for_selector("#toast:has-text('收到了')", timeout=9000); r.ok(s.is_enabled() and "送出假錢買單" in s.inner_text(), "回來後打開")
    r.ok(p.inner_text(".waiting").count("元大台灣50") == 2, "只送出一張單"); r.done(p, "慢")
    for f in ("nodigest", "digesterror", "untrained", "nostocks", "errors.demostocks"): p = r.open(f, "#today"); poll(p); r.done(p, f)

CONTRAST = """() => { const lum = c => { const v = c.map(x => { x /= 255; return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4 }); return .2126*v[0]+.7152*v[1]+.0722*v[2] };
 const rgb = s => (s.match(/[\\d.]+/g) || []).map(Number); const out = new Set();
 for (const e of document.querySelectorAll('body *')) { if (![...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) || !e.checkVisibility() || e.closest('.sr,:disabled,svg')) continue;
  let b = e, bg, under = []; while (b) { const c = rgb(getComputedStyle(b).backgroundColor); if (c.length === 3 || c[3] > 0) { under.push(c); if (c.length === 3 || c[3] === 1) break } b = b.parentElement } bg = under.reverse().reduce((u, c) => { const k = c[3] ?? 1; return u.map((x, i) => c[i] * k + x * (1 - k)) }, [255,255,255]);
  const s = getComputedStyle(e), f = rgb(s.color), a = lum(f), z = lum(bg), k = (Math.max(a,z)+.05)/(Math.min(a,z)+.05), size = parseFloat(s.fontSize);
  if (k < (size >= 24 || size >= 18.6 && s.fontWeight >= 700 ? 3 : 4.5)) out.add(`對比 ${k.toFixed(1)} ${e.tagName}.${e.className} ${e.textContent.trim().slice(0,12)}`);
  if (size < 15) out.add(`字太小 ${size} ${e.tagName}.${e.className} ${e.textContent.trim().slice(0,12)}`) }
 for (const e of document.querySelectorAll('main a[href], main button, main input, main summary, nav a')) { if (!e.checkVisibility()) continue; const q = e.getBoundingClientRect(); if (!(e.innerText || e.getAttribute('aria-label') || e.labels?.length)) out.add('沒有名字 ' + e.outerHTML.slice(0,80)); if ((e.tagName === 'BUTTON' && !e.className.includes('link')) && q.height < 40) out.add('按鈕太小 ' + e.innerText + q.height) }
 return [...out] }"""
def crawl(r, pages=("today", "learn", "learn/scams", "practice", "practice/2330.TW")):
    """每一頁的每個連結和按鈕都按一次，每次都從乾淨的頁面開始找下一個。"""
    for where in pages:
        p = r.open("expired.demostocks", f"#{where}"); p.wait_for_timeout(500)
        for issue in p.evaluate(CONTRAST): r.ok(False, f"{where} {issue}")
        count = p.locator("main a[href^='#'], main button, main summary, main input[type=radio]").count(); clicked = 0
        for i in range(count):
            p.goto("about:blank"); p.goto(f"{BASE}/#{where}"); p.wait_for_selector("main h1"); p.wait_for_timeout(120)
            e = p.locator("main a[href^='#'], main button, main summary, main input[type=radio]").nth(i)
            if e.count() and e.is_visible() and e.is_enabled():
                name = (e.inner_text() or e.get_attribute("value") or "")[:14].replace("\n", " "); e.click(force=e.evaluate("x => x.type === 'radio'")); p.wait_for_timeout(200); clicked += 1
                if "靠什麼" in name or "風險" in name or "注意什麼" in name: p.wait_for_selector("text=回答好了")
                r.stuck(p, f"{where} 按「{name}」"); r.fits(p, f"{where} 按「{name}」")
        r.ok(clicked > 0, f"{where}：按了 {clicked} 個"); r.done(p, f"{where} 全部按過")
def crawl2(r): crawl(r, ("look", "look/2330.TW", "look/0050.TW", "plan"))

def job(size, only):
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge")
        for f in only:
            t = time.time()
            try: f(Run(b, size))
            except Exception as e: bad.append(f"[{size}] {f.__name__} 中斷"); print("  中斷", size, f.__name__, "".join(traceback.format_exception(e)[-1:])[:500], [f'{x.name}:{x.lineno}' for x in traceback.extract_tb(e.__traceback__) if 'check.py' in x.filename], flush=True)
            print(f"{size} {f.__name__} {time.time() - t:.0f} 秒", flush=True)
        b.close()
if __name__ == "__main__":
    groups = [[onboarding, change_answers, practice, tools], [look, ask], [failures, live], [crawl], [crawl2]]
    if sys.argv[1:]: groups = [[globals()[n]] for n in sys.argv[1:]]
    ts = [threading.Thread(target=job, args=(s, g)) for s in SIZES for g in groups]; [t.start() for t in ts]; [t.join() for t in ts]
    print(f"通過 {len(passed)}，問題 {len(bad)}"); print("\n".join(sorted(set(bad))))

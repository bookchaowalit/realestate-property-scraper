# 06 — C4 Container

repo นี้มีสองส่วนที่ไม่เรียกกัน: บอต LINE สำหรับโคเอเจนต์ (`property/coagent/`) ที่ออนไลน์อยู่ และตัวอ่านประกาศห้อง (`scrape_property_listings.py`) ที่เก็บไว้เป็นโค้ดกับเทสต์ เพราะยังไม่อนุมัติให้ดึงข้อมูลจริง

อ่านจาก commit `da8d89f` เมื่อ 2026-12-31

```mermaid
flowchart TB
  AGENT["เอเจนต์: แชตส่วนตัวกับ LINE OA"]
  LINE["LINE Messaging API"]
  subgraph RW["Railway project coagent-line (Dockerfile.coagent)"]
    HOOK["FastAPI: POST /webhook ตรวจลายเซ็น, GET /health"]
    RULES["กฎอ่านโพสต์และจับคู่: parse, match, bot"]
    AI["ai: ใช้เมื่อกฎอ่านไม่ออก หรือเป็นรูป"]
    DB[("SQLite บน volume /data: แยกตามผู้ใช้ LINE")]
  end
  OPENAI["OpenAI Responses API, store: false"]
  subgraph OFF["ไม่ได้รันตามเวลา"]
    RUN["scrape_property_listings.py --dry-run"]
  end
  AGENT --> LINE
  LINE -->|x-line-signature| HOOK
  HOOK -->|ทำต่อหลังตอบ 200| RULES
  RULES --> DB
  RULES --> AI
  AI -->|ข้อความที่ซ่อนเบอร์แล้ว หรือรูป| OPENAI
  RULES -->|reply เท่านั้น ไม่ push| LINE
```

## ส่วนประกอบ

| ส่วน | ทำอะไร |
|---|---|
| `line_bot.py` | รับ webhook ตรวจ HMAC ตอบเฉพาะแชตส่วนตัว ข้าม event ที่ LINE ส่งซ้ำ |
| `parse.py` | แยกราคา ขนาด ย่าน สัตว์เลี้ยงด้วยกฎ และซ่อนเบอร์โทรกับ LINE ID |
| `match.py`, `bot.py` | จับคู่ห้องกับลูกค้า พร้อมเหตุผล และคำสั่งในแชต |
| `ai.py` | อ่านรูปหรือโพสต์ที่กฎอ่านไม่ออก จำกัดจำนวนครั้งต่อวัน (ค่าเริ่ม 300) |
| `store.py` | ตารางเดียว `posts` การอ่านและลบของเอเจนต์กรองด้วย `owner` |

## ข้อมูลส่วนตัว

- โพสต์เก็บแบบซ่อนเบอร์และ LINE ID แล้ว เอเจนต์เห็นเฉพาะโพสต์ที่ตัวเองส่ง และสั่งลบทั้งหมดได้
- รูปซ่อนข้อมูลก่อนส่งให้ OpenAI ไม่ได้ จึงซ่อนในข้อความที่ถอดกลับมา บอตไม่เก็บรูป
- โพสต์เก่ากว่า `COAGENT_KEEP_DAYS` (ค่าเริ่ม 60 วัน) ถูกลบตอนมีคนบันทึกโพสต์ใหม่ ถ้าไม่มีใครบันทึกเลย ของเก่าจะยังอยู่

## เมื่อบางส่วนล่ม

| ล่ม | ผล |
|---|---|
| OpenAI หรือครบโควตาวัน | ข้อความยังใช้กฎได้ รูปอ่านไม่ได้และบอตบอกให้ส่งใหม่ |
| LINE ตอนตอบกลับ | โพสต์บันทึกแล้วแต่เอเจนต์ไม่ได้คำตอบ มีบันทึกเตือนโดยไม่มีข้อความโพสต์ |
| โปรแกรมหยุดหลังตอบ 200 | event ที่ค้างหายไป เอเจนต์ต้องส่งใหม่ |
| volume หาย | โพสต์ที่บันทึกไว้หาย `/health` ยังตอบ 200 เพราะไม่ได้ตรวจฐานข้อมูล |

## ปล่อยและย้อนกลับ

รวมเข้า `main` แล้ว Railway สร้าง `Dockerfile.coagent` และปล่อย ย้อนกลับด้วยการ redeploy รุ่นก่อน ข้อมูลบน volume อยู่ต่อ

Sources: `property/coagent/`, `Dockerfile.coagent`, `README.md`, `PRODUCT.md`; บริการบน Railway จากทะเบียนระบบของ hub

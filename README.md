# J-INVESTECH Dashboard

ติดตาม News Generator และบัญชี MT5 ที่ใช้ `ICT_Operator` ผ่านหน้าเว็บบนเครื่องเดียวกัน ใช้ Python 3.10 ขึ้นไปและ SQLite ที่มากับ Python

## เปิดใช้งาน

ใช้ Windows user เดียวกับ MT5 เปิด `C:\src\ict-ops-dashboard` ใน File Explorer แล้วดับเบิลคลิก `start.cmd` เมื่อเห็นบรรทัด `Local: http://127.0.0.1:8765` ให้เปิด [dashboard บน localhost](http://127.0.0.1:8765/) และคงหน้าต่างคำสั่งไว้ กด `Ctrl+C` หรือปิดหน้าต่างเพื่อหยุด backend

เปิดผ่าน PowerShell ได้ด้วยคำสั่งด้านล่าง หากดับเบิลคลิก `start.ps1` แล้วเปิด Notepad ให้ใช้ `start.cmd` จาก File Explorer

```powershell
.\start.ps1
```

โปรแกรมอ่านข้อมูล EA จาก `%APPDATA%\MetaQuotes\Terminal\Common\Files\Dashboard\v1` และตรวจ `News\calendar.csv` กับ `News\calendar-gbp-usd.csv` ใน Common Files หากไม่พบ `News\calendar.csv` จะอ่าน `calendar.csv` ที่รากของ Common Files สำหรับการติดตั้งรุ่นเดิม Dashboard ยังอ่าน `config.json` และ `.state\sync.jsonl` จาก `ea-news-generator` ที่อยู่ข้างโปรเจกต์ ชื่องานตามกำหนดเริ่มต้นคือ `ICT-News-Calendar` หน้า News Service แสดงจำนวนไฟล์ที่ใช้ได้และผลการเขียนแยกตามไฟล์และปลายทาง

หากตำแหน่งติดตั้งต่างจากค่าเริ่มต้น ให้รัน `app.py` พร้อมระบุพาธ

```powershell
.\start.ps1 -AppArgs @('--common-files', 'D:\MT5\Common\Files', '--news-dir', 'D:\ea-news-generator')
```

ตรวจตัวเลือกทั้งหมดด้วย `.\start.ps1 -AppArgs @('--help')` ค่าเริ่มต้นใช้ 20 วินาทีตัดสินว่า heartbeat เก่า และใช้การตั้งค่าเวลา `Asia/Bangkok` ในหน้าเว็บและข้อความ Telegram

## ชื่อเล่นบัญชี

เปิดหน้ารายละเอียดบัญชี กรอก **Account nickname** แล้วกด **Save nickname** หากต้องการลบให้เว้นว่างแล้วกดบันทึก ชื่อเล่นแยกตามเลขบัญชีและเซิร์ฟเวอร์ เก็บใน `.state\account-nicknames.json` หรือในโฟลเดอร์เดียวกับฐานข้อมูลเมื่อใช้พาธฐานข้อมูลที่กำหนดเอง

## พักการส่งออเดอร์ใหม่

ใช้ **Pause entries** หรือ **Resume entries** ในตารางหน้าแรกสำหรับบัญชีที่ EA รองรับ รอจนแถวแสดง **Paused by Dashboard** ก่อนถือว่า EA ที่มี heartbeat ล่าสุดรับคำสั่งพักแล้ว คำสั่งเก็บในไฟล์ `entry-control.txt` ของบัญชีใน `Dashboard/v1` และคงอยู่หลังรีสตาร์ต การกลับมาอนุญาต entry ยังขึ้นกับ `EnableLiveTrading`, Algo Trading และกฎของ EA สถานะเปิดและ pending orders ที่ส่งไปแล้วใช้กฎเดิม

## แจ้งเตือน

- เมื่อเปิดหน้าอยู่ dashboard แจ้งเหตุการณ์ใหม่ในหน้าเว็บ กด **เปิดแจ้งเตือนเดสก์ท็อป** เพื่อให้ browser แสดงแจ้งเตือนของระบบด้วย
- Dashboard เก็บหนึ่งแถวต่อ `event_id` มีทั้งการวาง pending และแต่ละ fill เลือกตัวกรองบัญชีหรือประเภทเหตุการณ์ได้
- ครั้งแรกที่สร้างฐานข้อมูล ระบบนำเข้าประวัติก่อนเปิด dashboard และเหตุการณ์ที่ EA ระบุเวลา UTC ไม่ได้เพื่อแสดงในตาราง เหตุการณ์สองกลุ่มนี้ไม่เข้าแจ้งเตือนใหม่ ใช้เวลาเทรดเพื่อให้การกู้ไฟล์ประวัติของ EA ไม่ทำให้เกิดการแจ้งเตือนเก่า
- เก็บ `.state\dashboard.sqlite3` ไว้ข้ามการรีสตาร์ต ฐานข้อมูลเก็บประวัติ ID และคิว Telegram ควรรัน backend หนึ่งโปรเซสต่อฐานข้อมูล

### Telegram

สร้าง bot และเริ่มบทสนทนากับ bot หรือเพิ่ม bot ในกลุ่มปลายทาง เปิด Notepad แล้วบันทึกไฟล์ `.env` แบบ UTF-8 ไว้ข้าง `start.cmd` กรอก token และ chat ID ของคุณในไฟล์

```dotenv
ICT_TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN
ICT_TELEGRAM_CHAT_ID=YOUR_CHAT_ID
```

เปิด `start.cmd` ใหม่หลังบันทึก Dashboard อ่านค่าทั้งสองจาก `.env` ตอนเริ่มทำงาน หากไม่มีไฟล์นี้ จะใช้ environment variables ของ Windows ตามเดิม Git จะข้าม `.env` เพราะไฟล์มี token

Telegram ส่งจาก backend หลังเปิดใช้งานและเชื่อมต่ออินเทอร์เน็ตได้ แม้ปิดแท็บ dashboard ค่าเริ่มต้นแจ้ง pending เมื่อวาง และแจ้ง fill หนึ่งครั้งต่อบัญชีและ order ticket หากต้องการทุก fill ให้รัน `.\start.ps1 -AppArgs @('--telegram-mode', 'fill')` เหตุการณ์ที่นำเข้าในช่วงปิด Telegram จะอยู่ในประวัติ dashboard ส่วนคิวที่สร้างก่อนหยุด backend จะส่งต่อเมื่อเปิดกลับมา

การเชื่อมต่อที่ขาดหลัง Telegram รับข้อความอาจทำให้เกิดการส่งซ้ำเมื่อ retry ได้ กรณีถูกปฏิเสธจาก Bot API ด้วยข้อผิดพลาดถาวร dashboard จะแสดงจำนวนส่งไม่สำเร็จ

## ทดสอบ

```powershell
python -m unittest discover -s tests -v
```

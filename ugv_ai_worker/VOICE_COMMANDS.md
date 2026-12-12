# UGV Beast — פקודות קוליות (אב-טיפוס)

כל התקשורת הקולית באנגלית. ממשק ה-Web נשאר בעברית.

## איך זה עובד

```
מיקרופון המחשב (לחיצה על "דבר" בממשק ה-Web)
  → זיהוי דיבור: Whisper (small.en) על ה-GPU של המחשב
  → "stop" / "halt" / "emergency stop" מזוהים ישירות, בלי מודל השפה
  → כל השאר: מודל שפה קטן (Qwen2.5-1.5B-Instruct) בוחר כלי אחד מהרשימה הסגורה
  → שרת הרובוט (ugv_web) מבצע את הפקודה ומחזיר את משפט התשובה
  → הקראה: Piper (קול אנגלי) במחשב → רמקול הרובוט + דפדפן המפעיל
```

- הכל רץ בתוך שירות ה-AI השקט (`ugv_ai_worker`). מודלי הקול נטענים ל-GPU רק כשמצב קולי מופעל בממשק, ונפרקים כשמכבים אותו.
- הפקודה מבוצעת בשרת הרובוט ולא בשירות במחשב, כך שכל הבדיקות (E-Stop, מצב מיפוי) נמצאות במקום אחד.
- **המיקרופון הוא של המחשב:** דפדפנים חוסמים גישה למיקרופון באתר `http://` (כמו `http://<ROBOT_IP>:5000`), ולכן אי אפשר להקליט מהדפדפן.

## א. עצירה — מזוהה כמילה מדויקת, בלי מודל השפה

| מילים | מה נשלח | תשובה קולית |
|---|---|---|
| "stop", "halt" | ביטול ניווט (`cancel`) + עצירת מנועים | "Stopped." |
| "emergency stop" | עצירת חירום נעולה (`estop`) | "Emergency stop engaged." |

ביטול עצירת חירום אינו אפשרי בקול — רק מהממשק.

**כלל בטיחות:**
- מילת עצירה (stop / halt / freeze) **בכל מקום במשפט** עוצרת את הרובוט. גם "stop exploring after five minutes" עוצר, ומודל השפה לא מקבל את המשפט.
- Whisper שומע לפעמים מילה בודדת קצרה לא נכון. בבדיקה, "Stop" נשמע "Top" ו-"Halt" נשמע "Hold". לכן "top" או "hold" שנאמרים לבד נחשבים גם הם לעצירה, כי עצירה היא הטעות הבטוחה.

## ב. פקודות שמודל השפה מבין מתוך הקשר

| # | כלי | פרמטרים | מה מבוצע ברובוט | דוגמאות לניסוח | תשובה קולית |
|---|---|---|---|---|---|
| 1 | `start_exploration` | `minutes`: 1–120 (ברירת מחדל 5) | `explore` עם `max_minutes`, `return_home=true`, `auto_save=true` | "Explore the room", "Map this area for ten minutes" | "Starting exploration for 5 minutes." |
| 2 | `go_home` | — | `goto` ל-`x=0, y=0, yaw=0` | "Come back", "Return to base" | "Heading back to the start point." |
| 3 | `set_lights` | `target`: `base`/`head`/`both`, `state`: `on`/`off` | Socket.IO `lights` / `set_head_light` | "Turn on the lights", "It's dark in here" | "Lights on." |
| 4 | `take_photo` | `camera`: `top`/`bottom` (ברירת מחדל `top`) | `capture_photo` | "Take a picture" | "Photo saved." |
| 5 | `move_camera` | `direction`: `left`/`right`/`up`/`down`/`center`, `amount`: `small` 10° / `normal` 20° / `large` 45° | `nudge_gimbal` / `center_gimbal` (ימינה = `dpan` חיובי, למעלה = `dtilt` חיובי, כמו הג'ויסטיק) | "Look left", "Tilt up a bit", "Center the camera" | "Looking left." |
| 6 | `get_status` | `topic`: `battery`/`detections`/`activity` | קריאה בלבד | "How's your battery?", "What do you see?", "What are you doing?" | "Battery at 11.2 volts, about 53 percent." |

## ב2. נהיגה בדיבור

| # | כלי | פרמטרים | מה מבוצע ברובוט | דוגמאות לניסוח | תשובה קולית |
|---|---|---|---|---|---|
| 7 | `drive` | `direction`: `forward`/`backward`, `speed`: `slow`/`normal`/`fast` (לא חובה), `meters`: 0.1–5 (לא חובה) | נסיעה ישרה עד פקודה אחרת, או למרחק שנאמר | "Drive forward slowly", "Reverse", "Move forward two meters", "Back up a little" | "Driving forward slowly." |
| 8 | `turn` | `direction`: `left`/`right`, `degrees`: 5–360 (ברירת מחדל 90) | סיבוב במקום. אם הרובוט נסע לפני כן, הוא ממשיך לנסוע אחרי הסיבוב | "Turn left 30 degrees", "Turn right", "Turn around" | "Turning left 30 degrees, then driving forward again." |
| 9 | `change_speed` | `change`: `faster`/`slower` | עוברים בין שלוש מהירויות: איטי 0.10, רגיל 0.18, מהיר 0.28 מ'/ש' | "Speed up", "Slow down" | "Speeding up." |

- "Turn left" מסובב את **הרובוט**. "Look left" או "turn the camera left" מסובבים רק את **המצלמה** (כלי 5).
- מהירות שלא נאמרה במשפט לא משתנה. Qwen מוסיף לפעמים `normal` מעצמו, ולכן שירות ה-AI מוחק את המהירות אם אין במשפט מילה כמו slow, fast או speed.
- מספר הפקודות לא מוגבל: כל פקודה דורשת לחיצה אחת על "דבר", גם כשהרובוט נוסע.

**בטיחות (בשרת הרובוט, `ugv_web/backend/services/voice_drive.py`):**
- לולאה של 10 Hz שולחת `T:13` (מהירות קווית וזוויתית) ובודקת את הלידר בכל סבב. המסלול שנבדק הוא ברוחב הרובוט ועוד 6 ס"מ לכל צד.
- **מכשול לפני יציאה:** הרובוט לא זז, ועונה: "I see an obstacle ahead, about 35 centimeters away. I can't move forward."
- **מכשול בזמן נסיעה:** הרובוט עוצר ואומר מעצמו: "Obstacle ahead, about 35 centimeters away. I stopped." מרחק העצירה הוא 0.25 מ' מהפגוש, ועוד מטר לכל 1 מ'/ש' של מהירות.
- **בלי לידר** (ROS כבוי): הרובוט נוסע, אבל מזהיר: "Careful, my lidar is off, so I can't see obstacles." אם הלידר נעלם באמצע נסיעה, הרובוט עוצר.
- **הלידר הוא דו-ממדי:** הוא לא רואה חפצים נמוכים שנמצאים מתחת לגובה הסריקה.
- **נסיעה בלי יעד** נעצרת אחרי 30 שניות בלי פקודה קולית חדשה. "Speed up" ו-"slow down" מאפסים את הספירה.
- **המפעיל קודם:** כל פקודת נהיגה או עצירה מהממשק (ג'ויסטיק, מקשים, יציאה מהלשונית) מבטלת את הנהיגה הקולית מיד.
- **אובדן חיבור:** הרובוט עוצר כשלקוח מתנתק (דפדפן או שירות ה-AI). הוא עוצר גם כשמכבים את העוזר הקולי.
- **עצירת חירום** מבטלת את הנהיגה הקולית, ופקודות נהיגה נדחות כל עוד היא נעולה.
- **ניווט אוטונומי:** נהיגה קולית מבטלת ניווט Nav2 שרץ. בזמן נהיגה קולית Nav2 חסום, כמו בנהיגה ידנית, ומנגנון ה-Dead-man (500ms) עוצר את המנועים אם הלולאה נתקעת.
- **מדידת זווית:** ה-IMU של הרובוט מחזיר אפסים, ולכן הסיבוב נמדד לפי כיוון הרובוט במפה (ROS) כשיש מיקום תקף. בלי ROS הזווית מוערכת לפי זמן, ואפשר לכייל אותה במשתנה הסביבה `UGV_VOICE_TURN_GAIN`: היחס בין קצב הסיבוב בפועל לקצב שנשלח, ברירת מחדל 1.0.
- **נתקע:** אם המנועים דוחפים והרובוט לא זז 4 ס"מ במשך 3 שניות, או לא מסתובב 3° במשך 2.5 שניות, הוא עוצר ואומר "I'm stuck, so I stopped." ההתקדמות נמדדת לפי המיקום ב-ROS (כך מזהים גם זחלים שמחליקים), ובלי ROS לפי האנקודרים של הגלגלים. בנסיעה בפקודה קולית הרובוט רק עוצר. בניווט אוטונומי הוא גם נוסע אחורה (ראו `ugv_cont/autonomy/README.md`).
- **עוצמת סיבוב:** בסיבוב קולי נשלחת פקודת סיבוב (Z) כפולה מהרגיל, גם מעבר לתקרה `MAX_ESP32_Z` של הג'ויסטיק ו-Nav2. אפשר לשנות את המכפיל במשתנה הסביבה `UGV_VOICE_TURN_POWER`, ברירת מחדל 2.0.
- **מדידת מרחק:** לפי האודומטריה של הגלגלים (`odl`/`odr`). אם היא לא מתעדכנת, המרחק מוערך לפי זמן.

## ג. מקרים מיוחדים

- **חקירה כשאין מיפוי פעיל:** "I need a new map first. Start new mapping in the web UI." — לא מתחיל מיפוי חדש לבד.
- **עצירת חירום פעילה:** פקודות תנועה (1, 2, 7, 8) נדחות: "Emergency stop is active. Clear it in the web UI first." צילום, אורות, מצלמה ושאלות מצב ממשיכים לעבוד.
- **"What do you see" כשה-AI כבוי:** "AI detection is off. Turn it on in the web UI."
- **בקשה מחוץ לרשימה:** "Sorry, I can't do that yet." **בקשה לא ברורה:** שאלת הבהרה, בלי ביצוע.
- **לפני תנועה:** הרובוט מכריז מה הוא עושה ואז מבצע; "stop" זמין תמיד.

## ד. השמעה והשתקה

כל תשובה מושמעת ברמקול הרובוט ובדפדפן המפעיל. בממשק ה-Web יש שני מתגים — "רמקול הרובוט" ו"דפדפן המפעיל". ההגדרה נשמרת בשרת הרובוט וחלה על כל המכשירים המחוברים.

## ערוצי Socket.IO

| אירוע | כיוון | תוכן |
|---|---|---|
| `voice_settings_set` | דפדפן → שרת | `{enabled?, mute_robot?, mute_browser?}` |
| `voice_listen` | דפדפן → שרת → שירות ה-AI | בקשה להקליט משפט אחד |
| `voice_state` | שירות ה-AI → שרת | `{state, detail?, transcript?}` (`off`/`loading`/`ready`/`listening`/`thinking`/`speaking`/`error`) |
| `voice_command` | שירות ה-AI → שרת (עם ack) | `{tool, args, transcript}` → `{ok, say}` |
| `voice_reply_push` | שירות ה-AI → שרת | `{text, wav_b64, transcript}` |
| `voice_say` | שרת → שירות ה-AI | `{text}`: משפט שהרובוט אומר מעצמו (למשל עצירה מול מכשול). השירות מקריא אותו ב-Piper ומחזיר `voice_reply_push` עם `transcript` ריק. כשמודלי הקול לא טעונים, הרובוט מקריא ב-espeak |
| `voice_status` | שרת → כולם | הגדרות, מצב השירות, תמליל ותשובה אחרונים, ו-`drive` (`{active, kind, direction, speed}`) |
| `voice_reply` | שרת → דפדפנים | `{text, transcript, wav_b64?}` (`wav_b64` רק אם הדפדפן לא מושתק) |

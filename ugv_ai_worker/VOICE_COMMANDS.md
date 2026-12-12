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

## ג. מקרים מיוחדים

- **חקירה כשאין מיפוי פעיל:** "I need a new map first. Start new mapping in the web UI." — לא מתחיל מיפוי חדש לבד.
- **עצירת חירום פעילה:** פקודות תנועה (1, 2) נדחות: "Emergency stop is active. Clear it in the web UI first." צילום, אורות, מצלמה ושאלות מצב ממשיכים לעבוד.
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
| `voice_status` | שרת → כולם | הגדרות + מצב השירות + תמליל ותשובה אחרונים |
| `voice_reply` | שרת → דפדפנים | `{text, transcript, wav_b64?}` (`wav_b64` רק אם הדפדפן לא מושתק) |

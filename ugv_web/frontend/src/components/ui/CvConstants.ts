import type { CvMode, DetectionReaction, HeadLightMode, SpeedMode } from '../../types/robot';

export const CV_MODES: Array<{ id: CvMode; label: string; shortLabel: string; description: string }> = [
  { id: 'none', label: 'ללא זיהוי (רגיל)', shortLabel: 'ללא', description: 'זרם וידאו נקי ללא עיבוד ראייה ממוחשבת (חיסכון במעבד).' },
  { id: 'motion', label: 'זיהוי תנועה (Motion)', shortLabel: 'תנועה', description: 'הדגשת אזורי תנועה בפריים בזמן אמת.' },
  { id: 'face', label: 'זיהוי ומעקב פנים (OpenCV)', shortLabel: 'פנים', description: 'איתור פנים מהיר עם אפשרות מעקב גימבל.' },
  { id: 'objects', label: 'זיהוי אובייקטים (MobileNet)', shortLabel: 'אובייקטים', description: 'סיווג עצמים, אנשים וכלים ברשת נוירונים מקומית.' },
  { id: 'color', label: 'מעקב צבע מטרה (Color)', shortLabel: 'צבע', description: 'נעילה ומעקב אחרי טווח צבע HSV מוגדר.' },
  { id: 'mp_hand', label: 'מחוות כף יד (MediaPipe Hand)', shortLabel: 'כף יד', description: 'זיהוי מפרקי כף יד ומעקב תנועה.' },
  { id: 'mp_face', label: 'פנים מתקדם (MediaPipe Face)', shortLabel: 'MP פנים', description: 'זיהוי פנים מדויק מבוסס MediaPipe.' },
  { id: 'mp_pose', label: 'תנוחת גוף (MediaPipe Pose)', shortLabel: 'תנוחת גוף', description: 'מיפוי שלד ותנוחת גוף מלאה בפריים.' },
  { id: 'auto', label: 'עקיבת קו אוטומטית (Auto Line)', shortLabel: 'עקיבת קו', description: 'נסיעה עצמאית לאורך קו צבעוני באמצעות המצלמה.' },
];

export const DETECTION_REACTIONS: Array<{ id: DetectionReaction; label: string }> = [
  { id: 'none', label: 'ללא תגובה' },
  { id: 'capture', label: 'צילום אוטומטי' },
  { id: 'record', label: 'הקלטה אוטומטית' },
];

export const SPEED_MODES: Array<{ id: SpeedMode; label: string }> = [
  { id: 'slow', label: 'איטי' },
  { id: 'normal', label: 'רגיל' },
  { id: 'fast', label: 'מהיר' },
];

export const HEAD_LIGHT_MODES: Array<{ id: HeadLightMode; label: string }> = [
  { id: 'off', label: 'כבוי' },
  { id: 'auto', label: "אוטו'" },
  { id: 'on', label: 'דולק' },
];

export function formatDurationMmSs(totalSec: number): string {
  const m = Math.floor(totalSec / 60);
  const s = Math.floor(totalSec % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

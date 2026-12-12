import React, { useCallback, useEffect, useState } from 'react';
import {
  Camera,
  Download,
  Film,
  Image as ImageIcon,
  MessageSquare,
  Play,
  RefreshCw,
  Square,
  Trash2,
  Upload,
  Volume2,
  X,
} from 'lucide-react';
import { apiClient } from '../services/apiClient';
import { uiStore } from '../stores/uiStore';
import { VoicePanel } from '../components/voice/VoicePanel';
import type { AudioFileItem, MediaItem } from '../types/robot';

export const MediaAudioPage: React.FC = () => {
  const [activeTab, setActiveTab] = useState<'gallery' | 'audio'>('gallery');
  const [filterType, setFilterType] = useState<'all' | 'photo' | 'video'>('all');
  const [photos, setPhotos] = useState<MediaItem[]>([]);
  const [videos, setVideos] = useState<MediaItem[]>([]);
  const [loadingMedia, setLoadingMedia] = useState(true);
  const [lightboxItem, setLightboxItem] = useState<MediaItem | null>(null);

  // Audio & TTS state
  const [audioFiles, setAudioFiles] = useState<AudioFileItem[]>([]);
  const [playingFile, setPlayingFile] = useState<string | null>(null);
  const [volume, setVolume] = useState(0.8);
  const [ttsText, setTtsText] = useState('');
  const [uploading, setUploading] = useState(false);

  const refreshMedia = useCallback(async () => {
    setLoadingMedia(true);
    try {
      const res = await apiClient.getMediaItems();
      setPhotos(res.photos);
      setVideos(res.videos);
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'טעינת הגלריה נכשלה.',
      });
    } finally {
      setLoadingMedia(false);
    }
  }, []);

  const refreshAudio = useCallback(async () => {
    try {
      const res = await apiClient.getAudioFiles();
      setAudioFiles(res.files);
      setVolume(res.status.volume);
      setPlayingFile(res.status.playing);
    } catch {
      // Non-blocking if audio device absent
    }
  }, []);

  useEffect(() => {
    refreshMedia();
    refreshAudio();
  }, [refreshMedia, refreshAudio]);

  const combinedMedia: MediaItem[] = [
    ...(filterType !== 'video' ? photos : []),
    ...(filterType !== 'photo' ? videos : []),
  ];

  const handleDeleteMedia = (item: MediaItem) => {
    const typeHebrew = item.type === 'video' ? 'סרטון' : 'תמונה';
    uiStore.openConfirm({
      title: `למחוק את ה${typeHebrew} לצמיתות?`,
      description: `הקובץ "${item.filename}" יימחק מהרובוט. פעולה זו בלתי הפיכה.`,
      confirmLabel: `מחק ${typeHebrew} לצמיתות`,
      cancelLabel: 'השאר',
      danger: true,
      onConfirm: async () => {
        await apiClient.deleteMediaItem(item.type, item.filename);
        if (lightboxItem?.filename === item.filename) setLightboxItem(null);
        await refreshMedia();
        uiStore.addToast({ kind: 'success', message: `ה${typeHebrew} נמחק/ה מהרובוט.` });
      },
    });
  };

  const handleCaptureFirstPhoto = async () => {
    try {
      await apiClient.capturePhoto('top');
      await refreshMedia();
      uiStore.addToast({ kind: 'success', message: 'התמונה צולמה ונשמרה בגלריה.' });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בצילום תמונה',
      });
    }
  };

  const handleUploadAudio = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setUploading(true);
    try {
      for (const f of Array.from(files)) {
        const res = await apiClient.uploadAudio(f);
        setAudioFiles(res.files);
      }
      uiStore.addToast({ kind: 'success', message: 'קובץ השמע הועלה לרובוט בהצלחה.' });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'העלאת קובץ השמע נכשלה.',
      });
    } finally {
      setUploading(false);
    }
  };

  const handlePlayAudio = async (filename: string) => {
    try {
      const res = await apiClient.playAudio(filename);
      setPlayingFile(res.playing);
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בהשמעת הקובץ',
      });
    }
  };

  const handleStopAudio = async () => {
    await apiClient.stopAudio();
    setPlayingFile(null);
  };

  const handleVolumeChange = async (nextVol: number) => {
    setVolume(nextVol);
    try {
      await apiClient.setAudioVolume(nextVol);
    } catch {
      // ignore transient slider errors
    }
  };

  const handleSpeakTts = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ttsText.trim()) return;
    try {
      await apiClient.speakTts(ttsText);
      uiStore.addToast({ kind: 'success', message: 'נשלחה פקודת הקראה לרמקול הרובוט.' });
      setTtsText('');
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בהפעלת הקראת טקסט',
      });
    }
  };

  return (
    <>
      <div className="section-header">
        <div>
          <h1 className="type-title">מדיה ושמע</h1>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
            גלריית תמונות וסרטונים שצולמו ברובוט, ניגון קובצי אודיו והקראת טקסט (TTS)
          </p>
        </div>

        <div className="segmented" role="tablist" aria-label="תת-אזורים במדיה ושמע">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'gallery'}
            className={`segmented__btn ${activeTab === 'gallery' ? 'segmented__btn--active' : ''}`}
            onClick={() => setActiveTab('gallery')}
          >
            <ImageIcon size={16} strokeWidth={1.75} />
            <span>
              גלריית מדיה (<bdi>{photos.length + videos.length}</bdi>)
            </span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'audio'}
            className={`segmented__btn ${activeTab === 'audio' ? 'segmented__btn--active' : ''}`}
            onClick={() => setActiveTab('audio')}
          >
            <Volume2 size={16} strokeWidth={1.75} />
            <span>
              מערכת שמע ו-TTS (<bdi>{audioFiles.length}</bdi>)
            </span>
          </button>
        </div>
      </div>

      {activeTab === 'gallery' ? (
        <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
            <div className="segmented" role="group" aria-label="סינון סוג מדיה">
              <button
                type="button"
                className={`segmented__btn ${filterType === 'all' ? 'segmented__btn--active' : ''}`}
                onClick={() => setFilterType('all')}
              >
                הכול (<bdi>{photos.length + videos.length}</bdi>)
              </button>
              <button
                type="button"
                className={`segmented__btn ${filterType === 'photo' ? 'segmented__btn--active' : ''}`}
                onClick={() => setFilterType('photo')}
              >
                תמונות (<bdi>{photos.length}</bdi>)
              </button>
              <button
                type="button"
                className={`segmented__btn ${filterType === 'video' ? 'segmented__btn--active' : ''}`}
                onClick={() => setFilterType('video')}
              >
                סרטונים (<bdi>{videos.length}</bdi>)
              </button>
            </div>

            <button type="button" className="btn btn--secondary" onClick={refreshMedia}>
              <RefreshCw size={16} strokeWidth={1.75} />
              <span>רענן גלריה</span>
            </button>
          </div>

          {loadingMedia ? (
            <div className="media-grid" aria-busy="true" aria-label="טוען פריטי מדיה">
              {[1, 2, 3].map((n) => (
                <div
                  key={n}
                  className="card card--elevated"
                  style={{ aspectRatio: '16 / 9', opacity: 0.55 }}
                />
              ))}
            </div>
          ) : combinedMedia.length === 0 ? (
            <div className="empty-state">
              <Camera size={48} strokeWidth={1.5} color="var(--sys-text-muted)" />
              <h2 className="type-subtitle" style={{ color: 'var(--sys-text-primary)' }}>
                טרם נשמרו תמונות או סרטונים
              </h2>
              <p className="type-body prose-measure">
                תמונות סטילס והקלטות MP4 שתצלם מהמצלמות של ה-UGV Beast יופיעו כאן לצפייה, הורדה ומחיקה.
              </p>
              <button type="button" className="btn btn--primary" onClick={handleCaptureFirstPhoto}>
                <Camera size={18} strokeWidth={1.75} />
                <span>צלם תמונה ראשונה</span>
              </button>
            </div>
          ) : (
            <div className="media-grid">
              {combinedMedia.map((item) => (
                <article
                  key={`${item.type}-${item.filename}`}
                  className="card card--compact card--elevated"
                  style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}
                >
                  <div
                    className="camera-viewport"
                    style={{ cursor: 'pointer' }}
                    onClick={() => setLightboxItem(item)}
                  >
                    {item.type === 'photo' ? (
                      <img src={item.url} alt={item.filename} className="camera-viewport__img" loading="lazy" />
                    ) : (
                      <div
                        style={{
                          display: 'flex',
                          flexDirection: 'column',
                          alignItems: 'center',
                          gap: '8px',
                          color: '#EEF2F7',
                        }}
                      >
                        <Film size={36} strokeWidth={1.75} color="#38BDF8" />
                        <span className="type-caption">לחץ לניגון וידאו</span>
                      </div>
                    )}
                    <div className="hud-overlay-pill hud-overlay-pill--top-start">
                      <span>{item.format}</span>
                      <span>•</span>
                      <bdi>
                        {item.size_mb >= 0.1 ? `${item.size_mb} MB` : `${item.size_kb} KB`}
                      </bdi>
                    </div>
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                    <div style={{ minInlineSize: 0 }}>
                      <p
                        className="type-caption"
                        style={{
                          fontWeight: 600,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        <bdi>{item.filename}</bdi>
                      </p>
                      <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                        <bdi>{item.created_at}</bdi>
                      </p>
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <a
                        href={`${item.url}?download=1`}
                        download={item.filename}
                        className="btn btn--secondary btn--icon"
                        aria-label={`הורד את ${item.filename}`}
                        title="הורד למכשיר"
                      >
                        <Download size={16} strokeWidth={1.75} />
                      </a>
                      <button
                        type="button"
                        className="btn btn--danger-outline btn--icon"
                        aria-label={`מחק את ${item.filename}`}
                        title="מחק לצמיתות"
                        onClick={() => handleDeleteMedia(item)}
                      >
                        <Trash2 size={16} strokeWidth={1.75} />
                      </button>
                    </div>
                  </div>
                </article>
              ))}
            </div>
          )}
        </section>
      ) : (
        <div className="two-col-grid">
          {/* Audio Files Upload & Playback Card */}
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h2 className="type-subtitle">קובצי שמע ברובוט</h2>
              {playingFile && (
                <button type="button" className="btn btn--danger-outline" onClick={handleStopAudio}>
                  <Square size={16} strokeWidth={2} />
                  <span>עצור השמעה</span>
                </button>
              )}
            </div>

            {/* Drag & Drop / File Input Upload */}
            <label
              htmlFor="audio-upload-input"
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                handleUploadAudio(e.dataTransfer.files);
              }}
              style={{
                border: '1.5px dashed var(--sys-border-strong)',
                borderRadius: 'var(--ref-radius-md)',
                padding: '20px 16px',
                textAlign: 'center',
                cursor: 'pointer',
                background: 'var(--sys-surface-elevated)',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: '8px',
              }}
            >
              <Upload size={26} strokeWidth={1.75} color="var(--sys-action)" />
              <span className="type-body" style={{ fontWeight: 600 }}>
                {uploading ? 'מעלה קובץ לרובוט...' : 'העלה קובץ אודיו (גרירה או בחירה)'}
              </span>
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                תומך בקובצי MP3, WAV ו-OGG להשמעה ברמקול הרובוט
              </span>
              <input
                id="audio-upload-input"
                type="file"
                accept=".mp3,.wav,.ogg,audio/*"
                style={{ display: 'none' }}
                onChange={(e) => handleUploadAudio(e.target.files)}
              />
            </label>

            {/* Volume Control */}
            <div className="field" dir="ltr">
              <div
                dir="rtl"
                style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}
              >
                <label htmlFor="robot-volume-range" className="field__label">
                  עוצמת רמקול הרובוט
                </label>
                <bdi className="type-body" style={{ fontWeight: 700 }}>
                  {Math.round(volume * 100)}%
                </bdi>
              </div>
              <input
                id="robot-volume-range"
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={volume}
                onChange={(e) => handleVolumeChange(Number(e.target.value))}
                style={{ inlineSize: '100%', accentColor: 'var(--sys-action)' }}
              />
            </div>

            {/* Audio Files List */}
            {audioFiles.length === 0 ? (
              <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                לא נמצאו קובצי שמע בתיקיית הרובוט. העלה קובץ MP3 או WAV כדי להתחיל.
              </p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxBlockSize: '320px', overflowY: 'auto' }}>
                {audioFiles.map((af) => {
                  const isPlaying = playingFile === af.filename;
                  return (
                    <div
                      key={af.filename}
                      className="card card--compact card--elevated"
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: '10px',
                      }}
                    >
                      <div style={{ minInlineSize: 0 }}>
                        <p
                          className="type-body"
                          style={{
                            fontWeight: 600,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                        >
                          <bdi>{af.filename}</bdi>
                        </p>
                        <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                          {af.source} • <bdi>{af.size_kb} KB</bdi>
                        </p>
                      </div>

                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <button
                          type="button"
                          className={`btn ${isPlaying ? 'btn--danger-outline' : 'btn--primary'}`}
                          style={{ minHeight: '38px', padding: '6px 12px' }}
                          onClick={() =>
                            isPlaying ? handleStopAudio() : handlePlayAudio(af.filename)
                          }
                        >
                          {isPlaying ? <Square size={15} /> : <Play size={15} />}
                          <span>{isPlaying ? 'עצור' : 'נגן'}</span>
                        </button>

                        {af.deletable && (
                          <button
                            type="button"
                            className="btn btn--secondary btn--icon"
                            aria-label={`מחק קובץ שמע ${af.filename}`}
                            onClick={() =>
                              uiStore.openConfirm({
                                title: 'למחוק את קובץ השמע לצמיתות?',
                                description: `הקובץ "${af.filename}" יימחק מהרובוט.`,
                                confirmLabel: 'מחק קובץ שמע',
                                danger: true,
                                onConfirm: async () => {
                                  const res = await apiClient.deleteAudio(af.filename);
                                  setAudioFiles(res.files);
                                },
                              })
                            }
                          >
                            <Trash2 size={16} strokeWidth={1.75} />
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', alignSelf: 'start' }}>
          {/* English voice assistant (PC worker: Whisper + Qwen + Piper) */}
          <VoicePanel />

          {/* Text-to-Speech (TTS) Card */}
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <MessageSquare size={20} strokeWidth={1.75} color="var(--sys-action)" />
              <span>הקראת טקסט ברובוט (TTS)</span>
            </h2>
            <p className="type-caption prose-measure" style={{ color: 'var(--sys-text-secondary)' }}>
              שליחת הודעה קולית שתוקרא מיד דרך הרמקול המחובר ל-UGV Beast בשטח.
            </p>
            <form onSubmit={handleSpeakTts} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div className="field">
                <label htmlFor="tts-input" className="field__label">
                  טקסט להקראה
                </label>
                <textarea
                  id="tts-input"
                  rows={3}
                  className="textarea"
                  placeholder="הקלד הודעה להקראה ברמקול הרובוט (למשל: Robot approaching, clear the path)..."
                  value={ttsText}
                  onChange={(e) => setTtsText(e.target.value)}
                />
              </div>
              <button
                type="submit"
                className="btn btn--primary"
                disabled={!ttsText.trim()}
                style={{ alignSelf: 'flex-start' }}
              >
                <Volume2 size={18} strokeWidth={1.75} />
                <span>הקרא ברובוט</span>
              </button>
            </form>
          </section>
          </div>
        </div>
      )}

      {/* Media Lightbox / Video Player Modal (Media timeline stays LTR per UI §7.4!) */}
      {lightboxItem && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`תצוגת ${lightboxItem.filename}`}
          onClick={(e) => {
            if (e.target === e.currentTarget) setLightboxItem(null);
          }}
        >
          <div className="modal-card" style={{ inlineSize: 'min(860px, 100%)', padding: '16px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <p className="type-subtitle">
                  <bdi>{lightboxItem.filename}</bdi>
                </p>
                <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                  <bdi>{lightboxItem.created_at}</bdi>
                </p>
              </div>
              <button
                type="button"
                className="btn btn--secondary btn--icon"
                aria-label="סגור תצוגה"
                onClick={() => setLightboxItem(null)}
              >
                <X size={20} strokeWidth={1.75} />
              </button>
            </div>

            <div className="camera-viewport" dir="ltr">
              {lightboxItem.type === 'photo' ? (
                <img
                  src={lightboxItem.url}
                  alt={lightboxItem.filename}
                  className="camera-viewport__img"
                  style={{ objectFit: 'contain' }}
                />
              ) : (
                <video
                  src={lightboxItem.url}
                  controls
                  autoPlay
                  style={{ inlineSize: '100%', blockSize: '100%' }}
                />
              )}
            </div>
          </div>
        </div>
      )}
    </>
  );
};

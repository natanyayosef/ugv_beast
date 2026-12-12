import React, { useEffect, useState } from 'react';
import { Download, X } from 'lucide-react';
import { KeyboardController } from './components/controls/KeyboardController';
import { BottomTabBar, SideNav } from './components/layout/NavigationBars';
import { GlobalAlertBanners, TopStatusBar } from './components/layout/TopStatusBar';
import { ConfirmDialog } from './components/ui/ConfirmDialog';
import { ToastContainer } from './components/ui/ToastContainer';
import { CamerasPage } from './pages/CamerasPage';
import { ControlPage } from './pages/ControlPage';
import { MapAutonomyPage } from './pages/MapAutonomyPage';
import { MediaAudioPage } from './pages/MediaAudioPage';
import { SystemPage } from './pages/SystemPage';
import { wsClient } from './services/wsClient';
import { autonomyStore } from './stores/autonomyStore';
import { cameraStore } from './stores/cameraStore';
import { telemetryStore } from './stores/telemetryStore';
import { uiStore, useUiStore } from './stores/uiStore';
import { voiceStore } from './stores/voiceStore';

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}

export const App: React.FC = () => {
  const { route } = useUiStore();
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [installDismissed, setInstallDismissed] = useState(
    () => typeof localStorage !== 'undefined' && localStorage.getItem('ugv-pwa-dismissed') === '1'
  );

  useEffect(() => {
    wsClient.connect();

    const unsubConn = wsClient.onConnectionChange((connected) => {
      telemetryStore.setWsConnected(connected, wsClient.lastSeenTime);
      if (!connected) {
        cameraStore.updateAiDetections(null);
      }
    });

    const unsubTel = wsClient.onTelemetry((payload) => {
      telemetryStore.updateFromServer(payload.telemetry, payload.estop, wsClient.lastSeenTime);
      if (payload.cameras) {
        cameraStore.updateStatus(payload.cameras);
      }
      if (payload.ai) {
        cameraStore.updateAiStatus(payload.ai);
      }
      if (payload.autonomy) {
        autonomyStore.updateStatus(payload.autonomy);
      }
      if (payload.voice) {
        voiceStore.update(payload.voice);
      }
      if (payload.sounds) {
        telemetryStore.setSounds(payload.sounds);
      }
    });

    const unsubSounds = wsClient.onSounds((sounds) => telemetryStore.setSounds(sounds));

    const unsubCams = wsClient.onCamerasUpdated((cameras) => {
      cameraStore.updateStatus(cameras);
    });

    const unsubAiStatus = wsClient.onAiStatus((ai) => {
      cameraStore.updateAiStatus(ai);
    });

    const unsubAiDetections = wsClient.onAiDetections((detections) => {
      cameraStore.updateAiDetections(detections);
    });

    const unsubVoiceStatus = wsClient.onVoiceStatus((voice) => {
      voiceStore.update(voice);
    });

    // Spoken reply of the voice assistant: show it, and play it unless the operator browser is muted
    const unsubVoiceReply = wsClient.onVoiceReply((reply) => {
      // No transcript: the robot speaks by itself (e.g. it stopped for an obstacle while driving by voice)
      uiStore.addToast(
        reply.transcript
          ? { kind: 'info', message: `🎙 "${reply.transcript}" — ${reply.text}` }
          : { kind: 'warning', message: `🤖 ${reply.text}` }
      );
      if (reply.wav_b64 && !voiceStore.getState().mute_browser) {
        new Audio(`data:audio/wav;base64,${reply.wav_b64}`).play().catch(() => {
          // Autoplay blocked until the operator interacts with the page once
        });
      }
    });

    const unsubSafety = wsClient.onSafetyEvent((evt) => {
      if (evt.type === 'blur_autostop' && evt.message) {
        uiStore.addToast({ kind: 'info', message: evt.message });
      } else if (evt.type === 'watchdog_stop' && evt.message) {
        uiStore.addToast({ kind: 'warning', message: evt.message });
      }
    });

    const onBeforeInstall = (e: Event) => {
      e.preventDefault();
      setInstallPrompt(e as BeforeInstallPromptEvent);
    };
    window.addEventListener('beforeinstallprompt', onBeforeInstall);

    return () => {
      unsubConn();
      unsubTel();
      unsubSounds();
      unsubCams();
      unsubAiStatus();
      unsubAiDetections();
      unsubVoiceStatus();
      unsubVoiceReply();
      unsubSafety();
      window.removeEventListener('beforeinstallprompt', onBeforeInstall);
    };
  }, []);

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        דלג לתוכן הראשי
      </a>

      <KeyboardController />
      <TopStatusBar />
      <GlobalAlertBanners />

      {/* Non-intrusive PWA Add-to-Home-Screen Banner (UX §4 / AUX-01, AUX-03) */}
      {installPrompt && !installDismissed && (
        <div className="alert-banner alert-banner--info">
          <span>הוסף את UGV Beast למסך הבית לחוויית אפליקציה במסך מלא גם ללא אינטרנט.</span>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <button
              type="button"
              className="btn btn--primary"
              style={{ minHeight: '36px', padding: '4px 12px', fontSize: 'var(--ref-type-caption)' }}
              onClick={async () => {
                await installPrompt.prompt();
                setInstallPrompt(null);
              }}
            >
              <Download size={15} />
              <span>התקן אפליקציה</span>
            </button>
            <button
              type="button"
              className="btn btn--tertiary btn--icon"
              aria-label="סגור הצעת התקנה לצמיתות"
              style={{ minInlineSize: '36px', minHeight: '36px' }}
              onClick={() => {
                localStorage.setItem('ugv-pwa-dismissed', '1');
                setInstallDismissed(true);
              }}
            >
              <X size={16} />
            </button>
          </div>
        </div>
      )}

      <div className="app-workspace">
        <SideNav />

        <main id="main-content" className="main-stage" tabIndex={-1}>
          {route === 'control' && <ControlPage />}
          {route === 'map' && <MapAutonomyPage />}
          {route === 'cameras' && <CamerasPage />}
          {route === 'media' && <MediaAudioPage />}
          {route === 'system' && <SystemPage />}
        </main>
      </div>

      <BottomTabBar />
      <ConfirmDialog />
      <ToastContainer />
    </div>
  );
};

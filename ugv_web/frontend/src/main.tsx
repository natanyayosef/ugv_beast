import React from 'react';
import ReactDOM from 'react-dom/client';

// Offline-First bundled Heebo weights (400 Regular, 600 SemiBold, 700 Bold — Hebrew + Latin)
import '@fontsource/heebo/hebrew-400.css';
import '@fontsource/heebo/latin-400.css';
import '@fontsource/heebo/hebrew-600.css';
import '@fontsource/heebo/latin-600.css';
import '@fontsource/heebo/hebrew-700.css';
import '@fontsource/heebo/latin-700.css';

import './styles/tokens.css';
import './styles/global.css';
import { App } from './App';

// Register Offline-First Service Worker in production build
if ('serviceWorker' in navigator && import.meta.env.PROD) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {
      // Non-HTTPS LAN HTTP is normal on local robot IP; SW works on localhost or HTTPS
    });
  });
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

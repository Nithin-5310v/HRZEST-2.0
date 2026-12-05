// ─────────────────────────────────────────────────────────────
//  API_BASE_URL is environment-driven — set EXPO_PUBLIC_API_BASE_URL
//  and it is inlined at build time (Expo auto-loads .env / .env.production
//  and any EXPO_PUBLIC_* var, see mobile/.env.example).
//
//  PRODUCTION (set in .env.production or the EAS "production" build
//  profile's env — see eas.json):
//    EXPO_PUBLIC_API_BASE_URL=https://yourdomain.com
//
//  If EXPO_PUBLIC_API_BASE_URL is not set, we fall back to auto-detecting
//  the Expo dev-server host so `expo start` keeps working out of the box —
//  but this fallback is always http:// and is NEVER safe to ship.
//
//  SECURITY: Never ship a build pointing at http:// — Bearer
//  tokens are visible to anyone on the same network.
// ─────────────────────────────────────────────────────────────

import { Platform } from 'react-native';
import Constants from 'expo-constants';

const getDevHost = () => {
  try {
    const hostUri = Constants.expoConfig?.hostUri || Constants.manifest?.debuggerHost || Constants.manifest2?.extra?.expoGo?.developer?.tool;
    if (hostUri) {
      const ip = hostUri.split(':')[0];
      if (ip && ip !== 'localhost' && ip !== '127.0.0.1') {
        return ip;
      }
    }
  } catch (_) {}
  return Platform.OS === 'android' ? '10.0.2.2' : 'localhost';
};

const ENV_API_BASE_URL = process.env.EXPO_PUBLIC_API_BASE_URL;

if (!ENV_API_BASE_URL && !__DEV__) {
  // A production JS bundle with no configured API URL is a build
  // misconfiguration, not something to silently paper over with the
  // dev-host guess below.
  console.error(
    '[config] EXPO_PUBLIC_API_BASE_URL is not set in this production build. ' +
    'The app will fall back to a dev host and most API calls will fail.'
  );
}

const DEV_HOST = getDevHost();
export const API_BASE_URL = ENV_API_BASE_URL || `http://${DEV_HOST}:5000`;
// The website and the API are one server, so a company's portal is
// `${API_BASE_URL}/<company>/login` -- shown where signup and login mention it.
export const PORTAL_HOST = API_BASE_URL.replace(/^https?:\/\//, "").replace(/\/+$/, "");

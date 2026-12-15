import { Platform } from 'react-native';
import * as Notifications from 'expo-notifications';
import Constants from 'expo-constants';
import { registerEmployeePushToken, registerAdminPushToken } from '../api/client';

// Remote push now has a real backend (utils/push_utils.py, /api/push_token,
// /api/employee/push_token) -- unlike localNotifications.js's on-device-only
// reminder, this needs a token from Expo's push service, which in turn
// needs an EAS project (mobile/app.json's extra.eas.projectId). That
// project doesn't exist yet in this app -- getExpoPushTokenAsync() would
// throw without it, so this bails out cleanly rather than surfacing an
// error to the user; once `eas init` is run and the projectId is filled
// in, this starts working with no other code changes needed.
//
// Calling this repeatedly (setNotificationHandler included) is harmless --
// it's idempotent, so re-registering on every login is the simplest
// correct behavior rather than tracking "have we already done this."
//
// Expo Go itself (not just "no EAS project configured") is a second,
// separate reason this can't run: since SDK 53, expo-notifications throws
// immediately on remote-push APIs (even just setNotificationHandler's own
// internal listener setup) when running inside the generic Expo Go client
// -- "Use a development build instead of Expo Go" -- unrelated to whether
// a projectId exists. Constants.appOwnership is 'expo' only inside Expo
// Go; undefined/'standalone' in a real dev-client or store build, where
// this works normally with no other code changes needed.
const IS_EXPO_GO = Constants.appOwnership === 'expo';

if (!IS_EXPO_GO) {
  Notifications.setNotificationHandler({
    handleNotification: async () => ({
      shouldShowAlert: true,
      shouldPlaySound: false,
      shouldSetBadge: false,
      shouldShowBanner: true,
      shouldShowList: true,
    }),
  });
}

// The token this device registered, kept for sign-out (see devicePushToken).
let registeredToken = null;

export async function registerForPushNotifications(user) {
  if (!user || (user.role !== 'employee' && user.role !== 'admin')) return;
  if (IS_EXPO_GO) return;

  const projectId = Constants.expoConfig?.extra?.eas?.projectId;
  if (!projectId) return;

  try {
    const { status: existing } = await Notifications.getPermissionsAsync();
    let finalStatus = existing;
    if (existing !== 'granted') {
      const { status } = await Notifications.requestPermissionsAsync();
      finalStatus = status;
    }
    if (finalStatus !== 'granted') return;

    if (Platform.OS === 'android') {
      await Notifications.setNotificationChannelAsync('default', {
        name: 'default',
        importance: Notifications.AndroidImportance.DEFAULT,
      });
    }

    const { data: expoPushToken } = await Notifications.getExpoPushTokenAsync({ projectId });
    if (!expoPushToken) return;
    registeredToken = expoPushToken;

    if (user.role === 'employee') {
      await registerEmployeePushToken(expoPushToken, Platform.OS);
    } else {
      await registerAdminPushToken(expoPushToken, Platform.OS);
    }
  } catch (_) {
    // Best-effort, deliberately silent -- must never block or crash login.
  }
}

// This device's push token for sign-out, so the server stops sending the
// signed-out account's notifications here: the one registered this run, or
// (after an app restart, when registration hasn't run) Expo's, without ever
// asking for permission. null when there is none or it takes over 3 seconds:
// sign-out must never wait on it.
export async function devicePushToken() {
  if (registeredToken) return registeredToken;
  if (IS_EXPO_GO) return null;
  const projectId = Constants.expoConfig?.extra?.eas?.projectId;
  if (!projectId) return null;
  try {
    const { status } = await Notifications.getPermissionsAsync();
    if (status !== 'granted') return null;
    const lookup = Notifications.getExpoPushTokenAsync({ projectId }).then((r) => r?.data || null);
    const timeout = new Promise((resolve) => setTimeout(() => resolve(null), 3000));
    return await Promise.race([lookup, timeout]);
  } catch (_) {
    return null;
  }
}

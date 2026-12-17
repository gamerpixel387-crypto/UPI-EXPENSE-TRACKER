import { File, Paths } from 'expo-file-system';
import Storage from 'expo-sqlite/kv-store';
import { Alert } from 'react-native';

import { UpiListener } from '../../modules/upi-listener';
import { clearTracked, setSmsAlerts } from '../ingestion/sync';
import { forgetLastUser, onAccountDeleted } from './session';

/** Erase what this phone keeps. Only after the server has deleted the account. */
async function eraseFromPhone() {
  await clearTracked();
  setSmsAlerts(false);
  Storage.removeItemSync('reminder_card_hidden');
  const reply = new File(Paths.cache, 'assistant-reply.wav'); // the assistant's last spoken answer
  if (reply.exists) reply.delete();
  UpiListener?.stopTracking();
  forgetLastUser();
}

// Deleted here, on another phone or on the web page.
onAccountDeleted(async () => {
  await eraseFromPhone();
  Alert.alert('Account deleted', 'The account is gone, and its data has been erased from this phone. You can uninstall the app now.');
});

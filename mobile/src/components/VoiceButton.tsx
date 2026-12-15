import {
  AudioModule,
  createAudioPlayer,
  RecordingPresets,
  setAudioModeAsync,
  useAudioRecorder,
  useAudioRecorderState,
  type AudioPlayer,
} from 'expo-audio';
import { File, Paths } from 'expo-file-system';
import { useRef, useState } from 'react';
import { ActivityIndicator, Modal, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { api, ApiError, type AssistantResult } from '../lib/api';
import { AssistantCards } from './AssistantCards';
import { Body, Button, Muted, useTheme } from './ui';

/**
 * Floating push-to-talk mic, mounted once in the root layout so it is on every
 * screen. Hold to speak, release to send. Tap opens a text box instead, for
 * places where speaking aloud isn't practical.
 */
export function VoiceButton({ onPaywall }: { onPaywall: () => void }) {
  const t = useTheme();
  const insets = useSafeAreaInsets();
  const recorder = useAudioRecorder(RecordingPresets.HIGH_QUALITY);
  const rec = useAudioRecorderState(recorder);
  const player = useRef<AudioPlayer | null>(null);
  const holding = useRef(false); // finger still down
  const recording = useRef(false); // recorder actually started
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<AssistantResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [typing, setTyping] = useState(false);
  const [text, setText] = useState('');

  async function startRecording() {
    setError(null);
    const perm = await AudioModule.requestRecordingPermissionsAsync();
    if (!perm.granted) {
      setError('Microphone permission is needed for voice questions.');
      return;
    }
    await setAudioModeAsync({ playsInSilentMode: true, allowsRecording: true });
    await recorder.prepareToRecordAsync();
    recorder.record();
    recording.current = true;
  }

  async function onHoldStart() {
    holding.current = true;
    await startRecording();
    if (!holding.current) await stopAndSend(); // released while we were starting
  }

  async function onRelease() {
    if (!holding.current) return;
    holding.current = false;
    await stopAndSend();
  }

  async function handle(promise: Promise<AssistantResult>) {
    setBusy(true);
    setError(null);
    try {
      const r = await promise;
      setResult(r);
      if (r.audio_base64) await speak(r.audio_base64);
    } catch (e) {
      if (e instanceof ApiError && e.status === 402) {
        setResult(null);
        onPaywall();
      } else {
        setError(e instanceof ApiError ? e.message : 'Could not reach the assistant. Try again.');
      }
    } finally {
      setBusy(false);
    }
  }

  async function stopAndSend() {
    if (!recording.current) return;
    recording.current = false;
    await recorder.stop();
    await setAudioModeAsync({ playsInSilentMode: true, allowsRecording: false });
    if (recorder.uri) await handle(api.askVoice(recorder.uri));
  }

  async function speak(b64: string) {
    const file = new File(Paths.cache, 'assistant-reply.wav');
    if (file.exists) file.delete();
    await file.write(b64, { encoding: 'base64' });
    player.current?.remove();
    player.current = createAudioPlayer(file.uri);
    player.current.play();
  }

  function close() {
    player.current?.pause();
    setResult(null);
    setError(null);
    setTyping(false);
  }

  const open = busy || !!result || !!error || typing;

  return (
    <>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Ask the assistant. Hold to speak, tap to type."
        onLongPress={onHoldStart}
        onPressOut={onRelease}
        onPress={() => setTyping(true)}
        delayLongPress={250}
        style={[styles.fab, { bottom: insets.bottom + 20, backgroundColor: rec.isRecording ? t.danger : t.accent }]}>
        <Text style={styles.fabIcon}>{rec.isRecording ? '●' : '🎙'}</Text>
      </Pressable>

      <Modal visible={open} transparent animationType="slide" onRequestClose={close}>
        <Pressable style={styles.backdrop} onPress={close} />
        <View style={[styles.sheet, { backgroundColor: t.bg, paddingBottom: insets.bottom + 16 }]}>
          <ScrollView>
            {busy && <ActivityIndicator style={{ margin: 24 }} />}
            {error && <Body style={{ color: t.danger }}>{error}</Body>}
            {typing && !busy && !result && (
              <>
                <TextInput
                  autoFocus
                  value={text}
                  onChangeText={setText}
                  placeholder="e.g. How much did I spend on Swiggy this month?"
                  placeholderTextColor={t.muted}
                  style={[styles.input, { color: t.text, borderColor: t.line }]}
                  onSubmitEditing={() => text.trim() && handle(api.ask(text.trim()))}
                />
                <Button label="Ask" disabled={!text.trim()} onPress={() => handle(api.ask(text.trim()))} />
              </>
            )}
            {result && (
              <>
                {result.transcript && <Muted style={{ marginBottom: 6 }}>“{result.transcript}”</Muted>}
                <Body style={{ fontSize: 17, marginBottom: 12 }}>{result.text}</Body>
                <AssistantCards cards={result.cards} />
              </>
            )}
          </ScrollView>
          <Button label="Close" kind="secondary" onPress={close} />
        </View>
      </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  fab: { position: 'absolute', right: 20, width: 60, height: 60, borderRadius: 30, alignItems: 'center',
    justifyContent: 'center', elevation: 6, shadowColor: '#000', shadowOpacity: 0.2, shadowRadius: 8,
    shadowOffset: { width: 0, height: 4 } },
  fabIcon: { fontSize: 24, color: '#fff' },
  backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.35)' },
  sheet: { maxHeight: '75%', borderTopLeftRadius: 20, borderTopRightRadius: 20, padding: 20 },
  input: { borderWidth: 1, borderRadius: 12, padding: 12, fontSize: 16 },
});

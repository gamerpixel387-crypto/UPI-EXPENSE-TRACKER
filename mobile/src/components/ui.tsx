import type { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, useColorScheme, View, type ViewStyle } from 'react-native';

export const palette = {
  light: { bg: '#F7F6F3', card: '#FFFFFF', text: '#1C1B1F', muted: '#6B6870', line: '#E6E3DE',
    accent: '#2F6B4F', warn: '#B5651D', danger: '#B3261E', track: '#ECE9E4' },
  dark: { bg: '#121214', card: '#1D1D20', text: '#F2F0EC', muted: '#A19DA6', line: '#2C2B30',
    accent: '#7CC4A0', warn: '#E8A35C', danger: '#F2B8B5', track: '#2A292E' },
};

export function useTheme() {
  return palette[useColorScheme() === 'dark' ? 'dark' : 'light'];
}

export const inr = (n: number, dp = 0) =>
  '₹' + n.toLocaleString('en-IN', { minimumFractionDigits: dp, maximumFractionDigits: dp });

export function Card({ children, style }: { children: ReactNode; style?: ViewStyle }) {
  const t = useTheme();
  return (
    <View style={[styles.card, { backgroundColor: t.card, borderColor: t.line }, style]}>{children}</View>
  );
}

export function Title({ children }: { children: ReactNode }) {
  const t = useTheme();
  return <Text style={[styles.title, { color: t.text }]}>{children}</Text>;
}

export function Muted({ children, style }: { children: ReactNode; style?: object }) {
  const t = useTheme();
  return <Text style={[styles.muted, { color: t.muted }, style]}>{children}</Text>;
}

export function Body({ children, style }: { children: ReactNode; style?: object }) {
  const t = useTheme();
  return <Text style={[styles.body, { color: t.text }, style]}>{children}</Text>;
}

export function Button({ label, onPress, kind = 'primary', disabled }: {
  label: string; onPress: () => void; kind?: 'primary' | 'secondary' | 'danger'; disabled?: boolean;
}) {
  const t = useTheme();
  const bg = kind === 'primary' ? t.accent : 'transparent';
  const fg = kind === 'primary' ? t.card : kind === 'danger' ? t.danger : t.text;
  return (
    <Pressable
      accessibilityRole="button"
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => [styles.button, { backgroundColor: bg, borderColor: kind === 'primary' ? bg : t.line,
        opacity: disabled ? 0.5 : pressed ? 0.8 : 1 }]}>
      <Text style={[styles.buttonText, { color: fg }]}>{label}</Text>
    </Pressable>
  );
}

/** Horizontal spend gauge: fill turns amber past the alert threshold, red when over. */
export function Gauge({ label, spent, limit, threshold }: {
  label: string; spent: number; limit: number; threshold: number;
}) {
  const t = useTheme();
  const pct = limit > 0 ? spent / limit : 0;
  const color = pct > 1 ? t.danger : pct * 100 >= threshold ? t.warn : t.accent;
  const remaining = Math.max(limit - spent, 0);
  return (
    <View style={{ marginBottom: 14 }} accessible accessibilityLabel={
      `${label}: spent ${inr(spent)} of ${inr(limit)}, ${inr(remaining)} left`}>
      <View style={styles.gaugeHead}>
        <Body style={{ fontWeight: '600' }}>{label}</Body>
        <Muted>{pct > 1 ? `${inr(spent - limit)} over` : `${inr(remaining)} left`}</Muted>
      </View>
      <View style={[styles.track, { backgroundColor: t.track }]}>
        <View style={{ width: `${Math.min(pct, 1) * 100}%`, backgroundColor: color, height: '100%', borderRadius: 6 }} />
      </View>
      <Muted style={{ marginTop: 4 }}>{inr(spent)} of {inr(limit)}</Muted>
    </View>
  );
}

const styles = StyleSheet.create({
  card: { borderRadius: 16, padding: 16, marginBottom: 12, borderWidth: StyleSheet.hairlineWidth },
  title: { fontSize: 17, fontWeight: '700', marginBottom: 10 },
  muted: { fontSize: 13 },
  body: { fontSize: 15, lineHeight: 21 },
  button: { borderRadius: 12, paddingVertical: 13, paddingHorizontal: 16, alignItems: 'center', borderWidth: 1, marginTop: 8 },
  buttonText: { fontSize: 15, fontWeight: '600' },
  gaugeHead: { flexDirection: 'row', justifyContent: 'space-between', marginBottom: 6 },
  track: { height: 10, borderRadius: 6, overflow: 'hidden' },
});

import { ReactNode } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View, ViewStyle } from 'react-native';

import { colors, radius, type } from './theme';

type ButtonProps = {
  title: string;
  onPress: () => void;
  variant?: 'primary' | 'secondary' | 'dark' | 'danger' | 'link';
  disabled?: boolean;
  busy?: boolean;
};

export const Button = ({ title, onPress, variant = 'primary', disabled, busy }: ButtonProps) => {
  const look = buttonLooks[variant];
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: disabled || busy, busy }}
      onPress={onPress}
      disabled={disabled || busy}
      style={({ pressed }) => [
        styles.button,
        look.box,
        pressed && look.pressed,
        (disabled || busy) && styles.disabled,
      ]}
    >
      {busy ? <ActivityIndicator color={look.text.color} /> : <Text style={[styles.buttonText, look.text]}>{title}</Text>}
    </Pressable>
  );
};

const buttonLooks = {
  primary: { box: { backgroundColor: colors.primary }, pressed: { backgroundColor: colors.primaryPressed }, text: { color: '#FFFFFF' } },
  dark: { box: { backgroundColor: colors.ink }, pressed: { opacity: 0.85 }, text: { color: '#FFFFFF' } },
  secondary: {
    box: { backgroundColor: colors.background, borderWidth: 1, borderColor: colors.border },
    pressed: { backgroundColor: colors.surface },
    text: { color: colors.ink },
  },
  danger: {
    box: { backgroundColor: colors.background, borderWidth: 1, borderColor: colors.danger },
    pressed: { backgroundColor: colors.dangerSoft },
    text: { color: colors.danger },
  },
  link: { box: { height: 44 }, pressed: { opacity: 0.6 }, text: { color: colors.primary, fontSize: 15 } },
};

export const Card = ({ children, style }: { children: ReactNode; style?: ViewStyle }) => (
  <View style={[styles.card, style]}>{children}</View>
);

type BannerTone = 'info' | 'warning' | 'danger';

export const Banner = ({ tone, title, children }: { tone: BannerTone; title?: string; children: ReactNode }) => {
  const look = bannerLooks[tone];
  return (
    <View style={[styles.banner, { backgroundColor: look.bg }]} accessibilityRole={tone === 'info' ? undefined : 'alert'}>
      {title && <Text style={[type.label, { color: look.fg }]}>{title}</Text>}
      <Text style={[type.small, { color: look.fg }]}>{children}</Text>
    </View>
  );
};

const bannerLooks = {
  info: { bg: colors.infoSoft, fg: colors.info },
  warning: { bg: colors.warningSoft, fg: colors.warningText },
  danger: { bg: colors.dangerSoft, fg: colors.dangerText },
};

export const Stat = ({ label, value, color }: { label: string; value: string; color?: string }) => (
  <View style={styles.stat}>
    <Text style={styles.statLabel}>{label}</Text>
    <Text style={[styles.statValue, color ? { color } : null]}>{value}</Text>
  </View>
);

// A round badge with a short symbol, used at the top of result screens.
export const Badge = ({ symbol, tone }: { symbol: string; tone: 'success' | 'warning' | 'danger' | 'neutral' }) => {
  const look = badgeLooks[tone];
  return (
    <View style={[styles.badge, { backgroundColor: look.bg }]}>
      {symbol === '✓' ? (
        <View style={[styles.tick, { borderColor: look.fg }]} />
      ) : (
        <Text style={[styles.badgeText, { color: look.fg }]}>{symbol}</Text>
      )}
    </View>
  );
};

const badgeLooks = {
  success: { bg: colors.primary, fg: '#FFFFFF' },
  warning: { bg: colors.warningSoft, fg: colors.warning },
  danger: { bg: colors.dangerSoft, fg: colors.danger },
  neutral: { bg: colors.surface, fg: colors.text },
};

const styles = StyleSheet.create({
  button: { height: 56, borderRadius: radius.control, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 16 },
  buttonText: { fontSize: 17, fontWeight: '600' },
  disabled: { opacity: 0.5 },
  card: { backgroundColor: colors.background, borderWidth: 1, borderColor: colors.divider, borderRadius: radius.card, padding: 16, gap: 8 },
  banner: { borderRadius: radius.field, paddingVertical: 12, paddingHorizontal: 14, gap: 2 },
  stat: { flex: 1, backgroundColor: colors.surface, borderRadius: radius.field, padding: 12 },
  statLabel: { fontSize: 12, color: colors.muted },
  statValue: { fontSize: 18, fontWeight: '700', color: colors.ink, marginTop: 2, fontVariant: ['tabular-nums'] },
  badge: { width: 88, height: 88, borderRadius: 44, alignItems: 'center', justifyContent: 'center' },
  badgeText: { fontSize: 40, fontWeight: '700' },
  tick: { width: 22, height: 40, borderRightWidth: 7, borderBottomWidth: 7, transform: [{ rotate: '45deg' }], marginTop: -8 },
});

import { StyleSheet, Text, View } from 'react-native';

import { colors } from './theme';

// The Rōda wordmark (logo option B): the ō is a spoked wheel with a green hub, its macron floats above,
// and රෝද ("wheel" in Sinhala) sits under the name. Built from plain views, so it needs no SVG library.
// `size` is the font size of the English letters; everything else scales from it.
export const Logo = ({ size = 32, inverse = false }: { size?: number; inverse?: boolean }) => {
  const ink = inverse ? '#FFFFFF' : colors.ink;
  const accent = inverse ? '#FFFFFF' : colors.primary;
  const wheel = Math.round(size * 0.62);
  const rim = Math.max(2, Math.round(size * 0.1));
  const spoke = Math.max(1, Math.round(size * 0.035));
  const hub = Math.max(3, Math.round(size * 0.13));
  const letters = { fontSize: size, lineHeight: Math.round(size * 1.15), color: ink };

  return (
    <View style={styles.lockup} accessibilityRole="image" accessibilityLabel="Rōda, රෝද">
      <View style={styles.word}>
        <Text style={[styles.letters, letters]}>R</Text>
        <View style={{ width: wheel, marginHorizontal: Math.round(size * 0.04), marginBottom: Math.round(size * 0.2) }}>
          <View
            style={{
              alignSelf: 'center',
              width: Math.round(wheel * 0.7),
              height: Math.max(2, Math.round(size * 0.1)),
              borderRadius: size,
              backgroundColor: accent,
              marginBottom: Math.round(size * 0.07),
            }}
          />
          <View
            style={{
              width: wheel,
              height: wheel,
              borderRadius: wheel / 2,
              borderWidth: rim,
              borderColor: ink,
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <View style={{ position: 'absolute', width: spoke, height: wheel - rim * 2, backgroundColor: ink }} />
            <View style={{ position: 'absolute', height: spoke, width: wheel - rim * 2, backgroundColor: ink }} />
            <View style={{ width: hub, height: hub, borderRadius: hub / 2, backgroundColor: accent }} />
          </View>
        </View>
        <Text style={[styles.letters, letters]}>da</Text>
      </View>
      <Text style={[styles.sinhala, { fontSize: Math.round(size * 0.34), color: accent }]}>රෝද</Text>
    </View>
  );
};

const styles = StyleSheet.create({
  lockup: { alignItems: 'center' },
  word: { flexDirection: 'row', alignItems: 'flex-end' },
  letters: { fontWeight: '700', letterSpacing: -0.5 },
  sinhala: { fontWeight: '600', marginTop: -2 },
});

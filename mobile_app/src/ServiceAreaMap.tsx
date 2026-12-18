import { useMemo } from 'react';
import { StyleSheet, View } from 'react-native';
import { WebView } from 'react-native-webview';

import { colors, radius } from './theme';

// A small Leaflet map in a WebView: it needs no map API key and no native rebuild.
// Same Leaflet version and tiles as the operator page (/ops).
const page = (polygon: [number, number][]) => `<!DOCTYPE html>
<html><head>
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>html,body,#map{margin:0;height:100%;background:#F3F4F6}</style>
</head><body><div id="map"></div><script>
var area = ${JSON.stringify(polygon)};
var map = L.map('map', { zoomControl: false, attributionControl: true });
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '© OpenStreetMap' }).addTo(map);
var shape = L.polygon(area, { color: '${colors.primary}', weight: 2, dashArray: '6 4', fillOpacity: 0.08 }).addTo(map);
map.fitBounds(shape.getBounds(), { padding: [16, 16] });
</script></body></html>`;

export const ServiceAreaMap = ({ polygon }: { polygon: [number, number][] }) => {
  const html = useMemo(() => page(polygon), [polygon]);
  return (
    <View style={styles.frame} accessibilityLabel="Map of the service area">
      <WebView originWhitelist={['*']} source={{ html }} style={styles.map} scrollEnabled={false} />
    </View>
  );
};

const styles = StyleSheet.create({
  frame: { height: 200, borderRadius: radius.card, overflow: 'hidden', borderWidth: 1, borderColor: colors.divider },
  map: { flex: 1, backgroundColor: colors.surface },
});

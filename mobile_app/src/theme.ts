// Colours, sizes and type from the wireframes (docs/wireframes.md).
export const colors = {
  primary: '#0B7A55',
  primaryPressed: '#085C40',
  primarySoft: '#E7F3EE',
  ink: '#111827',
  text: '#374151',
  muted: '#4B5563',
  border: '#D1D5DB',
  divider: '#E5E7EB',
  surface: '#F3F4F6',
  background: '#FFFFFF',
  screen: '#F7F8F9',
  warning: '#B45309',
  warningSoft: '#FFF7ED',
  warningText: '#7C2D12',
  danger: '#B91C1C',
  dangerSoft: '#FEF2F2',
  dangerText: '#991B1B',
  info: '#1E3A8A',
  infoSoft: '#EFF6FF',
  camera: '#111827',
  cameraFrame: '#34D399',
};

export const radius = { card: 16, control: 14, field: 12, pill: 999 };

export const type = {
  display: { fontSize: 28, fontWeight: '700' as const, color: colors.ink },
  title: { fontSize: 18, fontWeight: '600' as const, color: colors.ink },
  body: { fontSize: 16, lineHeight: 24, color: colors.text },
  small: { fontSize: 14, lineHeight: 20, color: colors.muted },
  label: { fontSize: 14, fontWeight: '600' as const, color: colors.ink },
};

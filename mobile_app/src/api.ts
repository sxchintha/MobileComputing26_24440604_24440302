import { API_URL } from './config';

const TIMEOUT_MS = 10_000;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(code);
  }
}

export class NetworkError extends Error {}

export type Me = { email: string; wallet_cents: number; active_package: string | null };
export type Ride = {
  id: number;
  bike_id: number;
  status: string;
  started_at: string | null;
  ended_at?: string | null;
  fare_cents?: number | null;
  end_reason?: string | null;
  flagged_for_review?: boolean;
};

const MESSAGES: Record<string, string> = {
  invalid_credentials: 'Wrong email or password.',
  bike_not_found: 'That QR code is not a bike.',
  bike_unavailable: 'That bike is not available. Try another one.',
  no_package_or_balance: 'You need a package or enough wallet balance to unlock a bike.',
  ride_already_open: 'You already have a ride open.',
  spot_not_found: 'That QR code is not a parking spot.',
  spot_occupied: 'That spot is taken. Use another spot.',
  park_in_progress: 'The bike is already being locked at another spot.',
  too_far: 'The bike is too far from that spot. Park closer to the spot.',
  no_bike_position: 'The bike has not reported its position yet. Try again in a moment.',
  ride_not_active: 'This ride is not active.',
  ride_not_found: 'This ride was not found.',
  park_failed: 'The bike did not lock. Your ride is still open; try the spot again or use another spot.',
  unlock_failed: 'The bike did not unlock. Nothing was charged; try again.',
};

export const describeError = (error: unknown): string => {
  if (error instanceof ApiError) return MESSAGES[error.code] ?? `Request failed (${error.code}).`;
  if (error instanceof NetworkError) return 'Cannot reach the server. Check your connection.';
  return 'Something went wrong.';
};

const request = async <T>(path: string, options: { method?: string; token?: string; body?: object } = {}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      method: options.method ?? 'GET',
      signal: controller.signal,
      headers: {
        'Content-Type': 'application/json',
        ...(options.token ? { Authorization: `Bearer ${options.token}` } : {}),
      },
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
  } catch {
    throw new NetworkError();
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({ detail: undefined }));
    throw new ApiError(response.status, typeof detail === 'string' ? detail : 'invalid_request');
  }
  return (await response.json()) as T;
};

export const login = async (email: string, password: string) =>
  (await request<{ token: string }>('/auth/login', { method: 'POST', body: { email, password } })).token;

export const getMe = (token: string) => request<Me>('/me', { token });

export const getCurrentRide = (token: string) => request<Ride | null>('/rides/current', { token });

export type Geofence = { version: number; name: string; polygon: [number, number][]; margin_m: number };

export const getGeofence = () => request<Geofence>('/geofences/active', {});

export const getRide = (token: string, rideId: number) => request<Ride>(`/rides/${rideId}`, { token });

export const unlock = (token: string, bikeQr: string) =>
  request<Ride>('/rides/unlock', { method: 'POST', token, body: { bike_qr: bikeQr } });

export const park = (token: string, rideId: number, spotQr: string) =>
  request<Ride>(`/rides/${rideId}/park`, { method: 'POST', token, body: { spot_qr: spotQr } });

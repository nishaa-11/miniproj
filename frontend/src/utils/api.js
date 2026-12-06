const BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000/api';

let backendStatus = 'unknown'; // 'online' | 'offline' | 'unknown'
const listeners = new Set();

export function getBackendStatus() {
  return backendStatus;
}

export function setBackendStatus(next) {
  if (backendStatus !== next) {
    backendStatus = next;
    listeners.forEach((cb) => cb(next));
  }
}

export function subscribeBackendStatus(cb) {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

/**
 * Generic fetch wrapper for FastAPI backend calls.
 * Strictly uses live backend data with no hardcoded demo fallback.
 */
export async function fetchApi(endpoint, options = {}) {
  const url = `${BASE_URL}${endpoint}`;
  const defaultHeaders = {};
  if (!(options.body instanceof FormData)) {
    defaultHeaders['Content-Type'] = 'application/json';
  }

  try {
    const rawSession = localStorage.getItem('bharatcrs_session_v1');
    const session = rawSession ? JSON.parse(rawSession) : null;
    if (session?.token) {
      defaultHeaders['Authorization'] = `Bearer ${session.token}`;
    }
  } catch {
    // Ignore storage read errors
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), options.timeoutMs || 15000);

  const config = {
    ...options,
    signal: controller.signal,
    headers: {
      ...defaultHeaders,
      ...options.headers,
    },
  };

  try {
    const response = await fetch(url, config);
    clearTimeout(timeoutId);

    const contentType = response.headers.get('content-type') || '';
    const data = contentType.includes('application/json')
      ? await response.json()
      : await response.text();

    if (!response.ok) {
      if (response.status >= 500) {
        setBackendStatus('offline');
      }
      const error = new Error(data?.detail || response.statusText || 'API Error');
      error.status = response.status;
      error.data = data;
      throw error;
    }

    setBackendStatus('online');
    return data;
  } catch (error) {
    clearTimeout(timeoutId);
    if (error.name === 'AbortError') {
      throw new Error('The request took too long. Your complaint may already have been saved; check My Complaints before submitting it again.');
    }
    const isNetworkOrTimeout =
      error instanceof TypeError ||
      /failed to fetch|networkerror|load failed/i.test(error.message || '');

    if (isNetworkOrTimeout) {
      setBackendStatus('offline');
      throw new Error('Unable to reach the BharatCRS backend server. Please ensure FastAPI and MongoDB are running.');
    }
    throw error;
  }
}

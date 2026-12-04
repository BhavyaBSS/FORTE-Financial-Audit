import type { Api } from '../types/report';
import { mockApi } from './mock';
import { realApi } from './client';

/** Mock is the default: the app runs with no backend, no key and no internet beyond what the bundle contains. */
export const USE_MOCK = import.meta.env.VITE_USE_MOCK !== 'false';
export const api: Api = USE_MOCK ? mockApi : realApi;

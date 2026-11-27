export interface RateLimitBinding {
  limit(options: { key: string }): Promise<{ success: boolean }>;
}

export interface Env {
  TIKTOK_APP_ID: string;
  TIKTOK_AUTH_BASE: string;
  TIKTOK_API_BASE: string;
  TIKTOK_REDIRECT_URI?: string;
  LICENSE_PUBLIC_KEY: string;
  REVOKED_LICENSES: string;
  PORT_MIN: string;
  PORT_MAX: string;
  TIKTOK_APP_SECRET: string;
  STATE_HMAC_KEY: string;
  BROKER_SIGNING_KEY: string;
  RL_START?: RateLimitBinding;
  RL_CALLBACK?: RateLimitBinding;
  RL_REVOKE?: RateLimitBinding;
  RL_IP_START?: RateLimitBinding;
  RL_IP_REVOKE?: RateLimitBinding;
  /** Test-only. Production metadata does not set this, so the rate-limit bindings are used. */
  RATE_LIMIT_BACKEND?: string;
  /** Chỉ binding test. wrangler.toml không có biến này. */
  LICENSE_PRIVATE_KEY?: string;
}

export const VERSION = "1";

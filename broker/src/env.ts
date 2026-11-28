export interface RateLimitBinding {
  limit(options: { key: string }): Promise<{ success: boolean }>;
}

/** Phần D1 mà broker dùng (đủ để test bằng D1 thật của miniflare). */
export interface D1Like {
  prepare(sql: string): {
    bind(...values: unknown[]): {
      first(): Promise<unknown>;
      run(): Promise<unknown>;
      all(): Promise<{ results?: unknown[] }>;
    };
  };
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
  /** Khoá riêng sản xuất (PEM PKCS#8 hoặc base64 DER) ký license khi kích hoạt key. Secret. */
  LICENSE_SIGNING_KEY?: string;
  /** D1: bảng license_keys (schema.sql). */
  LICENSE_DB?: D1Like;
  RL_ACTIVATE?: RateLimitBinding;
  RL_START?: RateLimitBinding;
  RL_CALLBACK?: RateLimitBinding;
  RL_REVOKE?: RateLimitBinding;
  RL_IP_START?: RateLimitBinding;
  RL_IP_REVOKE?: RateLimitBinding;
  /** Worker V2: mã một lần để tạo tài khoản quản trị đầu tiên ở /admin/khoi-tao. Secret, xoá sau khi tạo. */
  ADMIN_SETUP_CODE?: string;
  /** Câu hiện cho khách chưa có gói (vd «Zalo 09xx…»). Biến thường, không phải secret. */
  SELLER_CONTACT?: string;
  /** Link tải app (tuỳ chọn), hiện ở trang chủ. */
  DOWNLOAD_WINDOWS?: string;
  DOWNLOAD_MAC?: string;
  /** Test-only. Production metadata does not set this, so the rate-limit bindings are used. */
  RATE_LIMIT_BACKEND?: string;
  /** Chỉ binding test. wrangler.toml không có biến này. */
  LICENSE_PRIVATE_KEY?: string;
}

export const VERSION = "1";

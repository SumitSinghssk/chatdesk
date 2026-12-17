import { request } from "@/app/(customer)/_lib/customerApi";
import { CUSTOMER_ENDPOINTS } from "@/config/endpoints/customer";
import type { MetaSignupResult } from "@/lib/metaSignup";

export interface WhatsAppConnection {
  waba_id: string;
  phone_number_id: string;
  has_access_token: boolean;
  has_app_secret: boolean;
  verify_token: string;
  webhook_url: string;
  display_phone_number: string | null;
  verified_name: string | null;
  quality_rating: string | null;
  messaging_limit_tier: string | null;
  status: "pending" | "connected" | "error";
  last_error: string | null;
  webhook_verified_at: string | null;
  last_event_at: string | null;
  graph_api_version: string;
  updated_at: string | null;
  /** manual: pasted keys; signup: Meta's window; coexistence: Meta's window, also used in the phone app */
  connection_type: "manual" | "signup" | "coexistence";
  /** when the connection to Meta has to be renewed; null = never */
  token_expires_at: string | null;
  onboarding: {
    needs_pin?: boolean;
    contacts?: "requested" | "failed";
    history?: "requested" | "failed" | "declined" | "done";
    progress?: number;
  };
}

/** Meta's signup window; off until the platform's Meta app is set up (META_* in backend/.env). */
export interface SignupOptions {
  enabled: boolean;
  app_id: string | null;
  config_id: string | null;
  graph_api_version: string;
  /** settings still empty in backend/.env (always empty on a live site) */
  missing: string[];
}

export interface NumberChoice {
  waba_id: string;
  phone_number_id: string;
  display_phone_number: string | null;
  verified_name: string | null;
  on_phone_app: boolean;
}

/** Meta's answer, or (when it covers several numbers) the ticket we got for it plus the chosen number. */
export type SignupInput = MetaSignupResult | { ticket: string; waba_id: string; phone_number_id: string };

export interface WhatsAppOverview {
  connection: WhatsAppConnection | null;
  counts: { messages: number; statuses: number; events: number };
  generated_at: string;
}

export interface ConnectionInput {
  waba_id: string;
  phone_number_id: string;
  access_token?: string;
  app_secret?: string;
}

const W = CUSTOMER_ENDPOINTS.WHATSAPP;

/** React Query keys for the workspace (the header chip, Overview and WhatsApp setup share them). */
export const WORKSPACE_QK = {
  ME: ["workspace", "me"] as const,
  OPTIONS: ["workspace", "auth-options"] as const,
  CONNECTION: ["workspace", "whatsapp", "connection"] as const,
  OVERVIEW: ["workspace", "whatsapp", "overview"] as const,
  SIGNUP: ["workspace", "whatsapp", "signup"] as const,
};

export const whatsappApi = {
  overview: () => request<WhatsAppOverview>("GET", W.OVERVIEW),
  connection: () => request<WhatsAppConnection | null>("GET", W.CONNECTION),
  save: (body: ConnectionInput) => request<WhatsAppConnection>("PUT", W.CONNECTION, body),
  signupOptions: () => request<SignupOptions>("GET", W.SIGNUP),
  signup: (body: SignupInput) =>
    request<WhatsAppConnection | { ticket: string; choose: NumberChoice[] }>("POST", W.SIGNUP, body),
  signupPin: (pin: string) => request<WhatsAppConnection>("POST", W.SIGNUP_PIN, { pin }),
  refresh: () => request<WhatsAppConnection>("POST", W.REFRESH),
  sendTest: (body: { to: string; text: string }) =>
    request<{ message_id: string | null }>("POST", W.TEST_MESSAGE, body),
  disconnect: () => request<null>("DELETE", W.CONNECTION),
};

/**
 * Meta's signup window (WhatsApp Embedded Signup). It hands back a one-time code, which only our server can use,
 * and, through window messages, the IDs of what the customer picked.
 *
 * We open the window ourselves instead of using Facebook's JavaScript SDK: the SDK ties the code to a hidden address
 * of its own, and Meta then refuses the code on our server ("redirect_uri is identical to the one you used").
 */

export interface MetaApp {
  app_id: string;
  config_id: string;
  graph_api_version: string;
}

export interface MetaSignupResult {
  code: string;
  /** where Meta sent the code; it has to be repeated exactly when the code is used */
  redirect_uri: string;
  waba_id?: string;
  phone_number_id?: string;
  business_id?: string;
  keep_app: boolean;
}

/** The customer closed Meta's window before finishing: nothing went wrong. */
export class SignupCancelled extends Error {}

/** Must be listed in the Meta app: Facebook Login for Business > Settings > Valid OAuth Redirect URIs. */
export const RETURN_PATH = "/meta-signup.html";
const CHANNEL = "meta-signup";
const KEEP_APP = "whatsapp_business_app_onboarding";
const KEEP_APP_FINISHED = "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING";
const CLOSED_GRACE_MS = 2500;

function isFacebook(origin: string) {
  try {
    const { protocol, hostname } = new URL(origin);
    return protocol === "https:" && (hostname === "facebook.com" || hostname.endsWith(".facebook.com"));
  } catch {
    return false;
  }
}

const id = (value: unknown) => (value ? String(value) : undefined);

/** Opens Meta's window; call it straight from a click. `keepApp`: the number stays in the WhatsApp Business app. */
export function openMetaSignup(app: MetaApp, keepApp: boolean): Promise<MetaSignupResult> {
  const redirectUri = `${window.location.origin}${RETURN_PATH}`;
  const state = crypto.randomUUID();
  const url = new URL(`https://www.facebook.com/${app.graph_api_version}/dialog/oauth`);
  url.search = new URLSearchParams({
    client_id: app.app_id,
    config_id: app.config_id,
    redirect_uri: redirectUri,
    state,
    response_type: "code",
    override_default_response_type: "true",
    display: "popup",
    extras: JSON.stringify({
      setup: {},
      sessionInfoVersion: "3",
      ...(keepApp ? { featureType: KEEP_APP } : {}),
    }),
  }).toString();

  const left = Math.max(0, window.screenX + (window.outerWidth - 700) / 2);
  const top = Math.max(0, window.screenY + (window.outerHeight - 800) / 2);
  const popup = window.open(url, "meta-signup", `popup,width=700,height=800,left=${left},top=${top}`);
  if (!popup)
    return Promise.reject(new Error("Your browser blocked Meta's window. Allow pop-ups and try again."));

  return new Promise((resolve, reject) => {
    let picked: Record<string, unknown> = {};
    let finishedWithApp = false;
    let problem: string | null = null;
    let closedAt = 0;

    const channel = new BroadcastChannel(CHANNEL);
    const finish = (done: () => void) => {
      clearInterval(watch);
      channel.close();
      window.removeEventListener("message", onMessage);
      done();
    };

    const onMessage = (event: MessageEvent) => {
      if (!isFacebook(event.origin) || typeof event.data !== "string") return;
      let message: { type?: string; event?: string; data?: Record<string, unknown> };
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      if (message?.type !== "WA_EMBEDDED_SIGNUP") return;
      if (message.event?.startsWith("FINISH")) {
        picked = message.data ?? {};
        finishedWithApp = message.event === KEEP_APP_FINISHED;
      } else if (message.data?.error_message) {
        problem = String(message.data.error_message);
      }
    };
    window.addEventListener("message", onMessage);

    channel.onmessage = ({ data }) => {
      if (data?.state !== state) return; // not the window this tab opened
      const { code, denied } = data;
      if (!code) {
        const reason = problem ?? data.error;
        finish(() =>
          reject(
            denied || !reason
              ? new SignupCancelled("Signup wasn't finished")
              : new Error(`Meta said: ${reason}`)
          )
        );
        return;
      }
      finish(() =>
        resolve({
          code,
          redirect_uri: redirectUri,
          waba_id: id(picked.waba_id),
          phone_number_id: id(picked.phone_number_id),
          business_id: id(picked.business_id),
          keep_app: finishedWithApp,
        })
      );
    };

    // closed by hand, or on an error page. Its last message may still be on the way
    const watch = setInterval(() => {
      if (!popup.closed) return;
      closedAt ||= Date.now();
      if (Date.now() - closedAt < CLOSED_GRACE_MS) return;
      finish(() =>
        reject(problem ? new Error(`Meta said: ${problem}`) : new SignupCancelled("Signup wasn't finished"))
      );
    }, 500);
  });
}

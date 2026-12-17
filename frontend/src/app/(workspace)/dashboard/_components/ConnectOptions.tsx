"use client";

import { Check, KeyRound, MessageSquarePlus, Smartphone, type LucideIcon } from "lucide-react";

import { Badge, Button, Card, CardBody } from "@/app/admin/_components/ui/index";

import type { useMetaSignup } from "../_lib/useMetaSignup";

function Option({
  icon: Icon,
  title,
  badge,
  text,
  points,
  action,
}: {
  icon: LucideIcon;
  title: string;
  badge?: string;
  text: string;
  points: string[];
  action: React.ReactNode;
}) {
  return (
    <Card className="flex flex-col">
      <CardBody className="flex flex-1 flex-col gap-4">
        <div className="flex items-start justify-between gap-2">
          <span className="bg-hover text-fg-muted inline-flex h-10 w-10 items-center justify-center rounded-lg">
            <Icon className="h-5 w-5" aria-hidden />
          </span>
          {badge && <Badge tone="success">{badge}</Badge>}
        </div>
        <div>
          <h3 className="text-fg text-base font-semibold">{title}</h3>
          <p className="text-fg-muted mt-1 text-sm">{text}</p>
        </div>
        <ul className="text-fg-muted flex-1 space-y-2 text-sm">
          {points.map((point) => (
            <li key={point} className="flex gap-2">
              <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden />
              <span>{point}</span>
            </li>
          ))}
        </ul>
        {action}
      </CardBody>
    </Card>
  );
}

/** How to connect a number: Meta's window (new number, or one used in the phone app), or pasted keys. */
export function ConnectOptions({
  signup,
  onManual,
}: {
  signup: ReturnType<typeof useMetaSignup>;
  onManual: () => void;
}) {
  const facebook = (mode: "new" | "app", variant: "primary" | "secondary") => (
    <Button
      fullWidth
      variant={variant}
      loading={signup.busy === mode}
      disabled={!signup.enabled || signup.busy !== null}
      onClick={() => void signup.start(mode)}
    >
      Continue with Facebook
    </Button>
  );

  return (
    <section aria-labelledby="connect-title" className="max-w-6xl">
      <h2 id="connect-title" className="text-fg text-lg font-semibold">
        How do you want to connect WhatsApp?
      </h2>
      <p className="text-fg-muted mt-1 mb-4 text-sm">
        Use a computer, allow pop-ups, and sign in with the Facebook account that manages your business.
      </p>
      {signup.missing.length > 0 && (
        <div
          role="status"
          className="mb-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
        >
          <p className="font-semibold">The Facebook options need setup</p>
          <p className="mt-1">
            Fill in{" "}
            {signup.missing.map((key, i) => (
              <span key={key}>
                {i > 0 && (i === signup.missing.length - 1 ? " and " : ", ")}
                <code className="font-semibold">{key}</code>
              </span>
            ))}{" "}
            in backend/.env, then restart the API. Customers on your live site don&apos;t see this message.
          </p>
        </div>
      )}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Option
          icon={MessageSquarePlus}
          title="Connect a new number"
          badge="Recommended"
          text="For a number that isn't on WhatsApp yet."
          points={[
            "Confirm the number with a code by SMS or call",
            "Mobile or landline, about 5 minutes",
            "Used only here, not in the WhatsApp phone app",
          ]}
          action={facebook("new", "primary")}
        />
        <Option
          icon={Smartphone}
          title="Keep your WhatsApp Business app"
          text="Use your current number here and on your phone."
          points={[
            "Scan a QR code with the WhatsApp Business app",
            "Copy your contacts and up to 6 months of chats",
            "Open the phone app at least every 14 days to stay connected",
          ]}
          action={facebook("app", "secondary")}
        />
        <Option
          icon={KeyRound}
          title="Connect manually"
          text="For developers with their own Meta app."
          points={[
            "Paste your account ID, phone number ID and token",
            "Add a webhook URL in your Meta app",
            "You keep full control of the Meta app",
          ]}
          action={
            <Button fullWidth variant="secondary" disabled={signup.busy !== null} onClick={onManual}>
              Enter keys
            </Button>
          }
        />
      </div>
    </section>
  );
}

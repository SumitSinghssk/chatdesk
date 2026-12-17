"use client";

import { useState, type FormEvent } from "react";
import { ExternalLink } from "lucide-react";
import { toast } from "sonner";

import { Button, buttonClasses, Card, CardBody, Input } from "@/app/admin/_components/ui/index";
import { CustomerApiError, errorMessage } from "@/app/(customer)/_lib/customerApi";

import { whatsappApi, type WhatsAppConnection } from "../_lib/whatsappApi";
import { CardHeader } from "./CardHeader";

const WHATSAPP_MANAGER = "https://business.facebook.com/latest/whatsapp_manager/overview";

/** The number had a two-step verification PIN already: its owner has to enter it once. */
export function PinCard({ onDone }: { onDone: (connection: WhatsAppConnection) => void }) {
  const [pin, setPin] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = await whatsappApi.signupPin(pin);
      toast.success(res.message ?? "WhatsApp number connected");
      onDone(res.data);
    } catch (err) {
      setError((err instanceof CustomerApiError && err.errors.pin) || errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader title="Enter your two-step verification PIN" />
      <CardBody>
        <form onSubmit={submit} className="space-y-4" noValidate>
          <p className="text-fg-muted text-sm">
            This number was used with WhatsApp&apos;s API before and has a 6-digit PIN. If nobody remembers
            it, turn off two-step verification for the number in WhatsApp Manager, then enter any new PIN
            here.
          </p>
          <Input
            label="6-digit PIN"
            name="pin"
            inputMode="numeric"
            autoComplete="off"
            maxLength={6}
            value={pin}
            onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))}
            error={error}
          />
          <Button type="submit" loading={busy} disabled={pin.length !== 6}>
            Finish connecting
          </Button>
        </form>
      </CardBody>
    </Card>
  );
}

function historyText({ contacts, history, progress }: WhatsAppConnection["onboarding"]) {
  if (history === "done")
    return "Your contacts and chats are copied. Old chats are in the inbox under Resolved.";
  if (history === "declined") return "You chose not to share old chats, so only new messages appear here.";
  if (history === "failed" || contacts === "failed")
    return "Copying hasn't started yet. We try again every hour for the first 24 hours.";
  if (progress) return `Copying your chats: ${progress}%. Keep the WhatsApp Business app open on your phone.`;
  return "Waiting for your contacts and chats. Keep the WhatsApp Business app open on your phone.";
}

/** What's left to do, or good to know, after connecting through Meta's window. */
export function AfterSignupCard({ connection }: { connection: WhatsAppConnection }) {
  const keepsApp = connection.connection_type === "coexistence";
  return (
    <Card>
      <CardHeader title="Good to know" />
      <CardBody className="space-y-4 text-sm">
        {keepsApp && (
          <div>
            <p className="text-fg font-medium">Contacts and chats from your phone</p>
            <p className="text-fg-muted mt-1" aria-live="polite">
              {historyText(connection.onboarding)}
            </p>
          </div>
        )}
        {keepsApp && (
          <div>
            <p className="text-fg font-medium">Keep the phone app active</p>
            <p className="text-fg-muted mt-1">
              Open it at least every 14 days, or WhatsApp disconnects this number. Turn off its greeting and
              away messages so customers don&apos;t get two replies. Group chats stay on the phone.
            </p>
          </div>
        )}
        <div>
          <p className="text-fg font-medium">Add a payment card in Meta</p>
          <p className="text-fg-muted mt-1">
            Meta charges your business directly for campaigns and template messages. Add a card in WhatsApp
            Manager to send them.
          </p>
          <a
            href={WHATSAPP_MANAGER}
            target="_blank"
            rel="noreferrer"
            className={buttonClasses("secondary", "sm", { className: "mt-3" })}
          >
            Open WhatsApp Manager
            <ExternalLink className="h-3.5 w-3.5" aria-hidden />
          </a>
        </div>
      </CardBody>
    </Card>
  );
}

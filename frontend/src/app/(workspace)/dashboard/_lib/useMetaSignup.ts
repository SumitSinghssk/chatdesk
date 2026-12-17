"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";

import { CustomerApiError, errorMessage } from "@/app/(customer)/_lib/customerApi";
import { openMetaSignup, SignupCancelled, type MetaApp } from "@/lib/metaSignup";

import {
  WORKSPACE_QK,
  whatsappApi,
  type NumberChoice,
  type SignupInput,
  type WhatsAppConnection,
} from "./whatsappApi";

export type SignupMode = "new" | "app";

const messageOf = (err: unknown) =>
  err instanceof Error && !(err instanceof CustomerApiError) ? err.message : errorMessage(err);

/** "Continue with Facebook": whether it's offered, and running it from click to connected number. */
export function useMetaSignup(onConnected: (connection: WhatsAppConnection) => void) {
  const [busy, setBusy] = useState<SignupMode | null>(null);
  // Meta gave access to several numbers without saying which one to use
  const [choice, setChoice] = useState<{ ticket: string; numbers: NumberChoice[] } | null>(null);
  const [choosing, setChoosing] = useState<string | null>(null);
  const options = useQuery({
    queryKey: WORKSPACE_QK.SIGNUP,
    queryFn: async () => (await whatsappApi.signupOptions()).data,
    staleTime: Infinity,
  });
  const enabled = !!options.data?.enabled;
  const missing = options.data?.missing ?? [];

  const submit = async (body: SignupInput) => {
    const res = await whatsappApi.signup(body);
    if ("choose" in res.data) {
      setChoice({ ticket: res.data.ticket, numbers: res.data.choose });
      return;
    }
    setChoice(null);
    onConnected(res.data);
    if (res.data.status === "connected") toast.success(res.message ?? "WhatsApp number connected");
    else toast.warning(res.message ?? "One step is left");
  };

  const start = async (mode: SignupMode) => {
    if (!enabled || busy) return;
    if (window.location.protocol !== "https:") {
      toast.error("Facebook only opens on a secure (https://) address.");
      return;
    }
    setBusy(mode);
    try {
      await submit(await openMetaSignup(options.data as MetaApp, mode === "app"));
    } catch (err) {
      if (err instanceof SignupCancelled) toast.info("You closed Meta's window before finishing.");
      else toast.error(messageOf(err));
    } finally {
      setBusy(null);
    }
  };

  const pick = async (number: NumberChoice) => {
    if (!choice) return;
    setChoosing(number.phone_number_id);
    try {
      await submit({
        ticket: choice.ticket,
        waba_id: number.waba_id,
        phone_number_id: number.phone_number_id,
      });
    } catch (err) {
      toast.error(messageOf(err));
    } finally {
      setChoosing(null);
    }
  };

  return {
    enabled,
    missing,
    /** offer the Facebook options: they work, or (in development) we can say what they still need */
    offered: enabled || missing.length > 0,
    loading: options.isLoading,
    busy,
    start,
    numbers: choice?.numbers ?? null,
    choosing,
    pick,
    closeNumbers: () => setChoice(null),
  };
}

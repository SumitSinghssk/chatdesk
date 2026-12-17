"use client";

import { Badge, Button, Modal } from "@/app/admin/_components/ui/index";

import type { useMetaSignup } from "../_lib/useMetaSignup";

/** Meta shared several numbers: the customer says which one this workspace should use. */
export function ChooseNumberModal({ signup }: { signup: ReturnType<typeof useMetaSignup> }) {
  return (
    <Modal
      open={!!signup.numbers}
      onClose={signup.closeNumbers}
      title="Which number do you want to use here?"
      description="Facebook gave access to these numbers. You can add the others later."
    >
      <ul className="divide-line divide-y">
        {signup.numbers?.map((number) => (
          <li key={number.phone_number_id} className="flex items-center justify-between gap-3 py-3">
            <div className="min-w-0">
              <p className="text-fg font-medium">{number.display_phone_number ?? number.phone_number_id}</p>
              <p className="text-fg-muted truncate text-sm">
                {number.verified_name ?? "No display name yet"}
              </p>
              {number.on_phone_app && <Badge tone="info">On the WhatsApp Business app</Badge>}
            </div>
            <Button
              size="sm"
              loading={signup.choosing === number.phone_number_id}
              disabled={signup.choosing !== null}
              onClick={() => void signup.pick(number)}
            >
              Use this number
            </Button>
          </li>
        ))}
      </ul>
    </Modal>
  );
}

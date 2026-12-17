# WhatsApp connection options (like Wati)

Approved in chat on 2026-12-17, then widened the same day: "check wati and other platform how they work ... i want
same way here".

## Why

Pasting Meta IDs and tokens is too technical for most businesses. Wati, Interakt and Chatwoot open Meta's own signup
window (Embedded Signup) instead, and also let a business keep its WhatsApp Business phone app.

## What the customer sees (WhatsApp setup)

1. **Connect a new number**: Meta's window, a code by SMS or call, done.
2. **Keep your WhatsApp Business app** (Coexistence): Meta's window, scan a QR code, the phone app keeps working.
   Contacts and up to 6 months of chats are copied if the business agrees in Meta's window.
3. **Connect manually**: the existing form, unchanged.

1 and 2 are hidden until the platform's Meta app is configured (`META_*` in `backend/.env`).

## How it works

- The browser only passes on Meta's 5-minute code and the IDs. The server swaps the code for the business's token and
  checks with that token that the WhatsApp account and number really belong to it.
- Numbers connected through Meta's window share one webhook, `/api/v1/website/whatsapp/webhook`, signed with the app
  secret and routed by phone number ID. Manual numbers keep their own URLs and never receive events from the shared one.
- One number connected through Meta's window belongs to one ChatDesk number (database constraint).
- Tokens may expire (60 days with Meta's standard template): managers are told 7, 3 and 1 days before, and can reconnect.
- Messages sent from the phone app appear in the inbox, stop a running chatbot and end the customer's wait.
- Imported history never triggers notifications, automatic replies or integrations. Chats it creates are "resolved".

## Approaches considered

- Manual only: too technical for most customers.
- Going through another provider: adds cost and dependence.
- Meta Embedded Signup beside the manual form: **chosen**.

## Not included

Subscription billing, paying Meta on the customer's behalf, buying phone numbers, and applying edits or deletes made in
the phone app.

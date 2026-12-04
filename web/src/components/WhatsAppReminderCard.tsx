import { useEffect, useState } from "react";
import { ApiError, api } from "../api";
import { REMINDER_HOURS, reminderTimeLabel } from "../reminderTime";

interface ReminderState {
  available: boolean;
  enabled: boolean;
  phone: string;
  send_hour: number;
  last_sent: { local_date: string; channel: string; status: string } | null;
}

const CHANNEL = { whatsapp: "WhatsApp", push: "phone notification" } as Record<string, string>;

/** The owner's daily WhatsApp reminder. Hidden on servers where WhatsApp is not set up. */
export default function WhatsAppReminderCard({ defaultPhone }: { defaultPhone: string }) {
  const [state, setState] = useState<ReminderState | null>(null);
  const [phone, setPhone] = useState(defaultPhone);
  const [hour, setHour] = useState(20);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; tone: "ok" | "error" } | null>(null);

  useEffect(() => {
    let live = true;
    api.get<ReminderState>("/api/reminders/whatsapp")
      .then((s) => {
        if (!live) return;
        setState(s);
        if (s.phone) setPhone(s.phone);
        setHour(s.send_hour);
      })
      .catch(() => { if (live) setState({ available: false, enabled: false, phone: "", send_hour: 20, last_sent: null }); });
    return () => { live = false; };
  }, []);

  if (!state || !state.available) return null;

  async function save(enabled: boolean) {
    setBusy(true);
    setMessage(null);
    try {
      const next = await api.put<ReminderState & { message?: string }>("/api/reminders/whatsapp", { phone, send_hour: hour, enabled });
      setState(next);
      setPhone(next.phone);
      setMessage({ text: enabled ? "Reminder is on. You'll get one message a day." : "Reminder is off.", tone: "ok" });
    } catch (err) {
      setMessage({ text: err instanceof ApiError ? err.message : "Could not save the reminder.", tone: "error" });
    } finally {
      setBusy(false);
    }
  }

  async function sendTest() {
    setBusy(true);
    setMessage(null);
    try {
      const res = await api.post<{ message: string }>("/api/reminders/whatsapp/test", {});
      setMessage({ text: res.message, tone: "ok" });
    } catch (err) {
      setMessage({ text: err instanceof ApiError ? err.message : "The test message could not be sent.", tone: "error" });
    } finally {
      setBusy(false);
    }
  }

  const last = state.last_sent;
  return (
    <section className="sb-panel" aria-labelledby="reminder-title">
      <h3 id="reminder-title" className="text-sm font-semibold text-slate-900">Daily WhatsApp reminder</h3>
      <p className="sb-help">A nudge to record the day's sales and expenses, if you haven't recorded anything yet.</p>

      <div className="sb-field">
        <label htmlFor="reminder-phone">WhatsApp number</label>
        <input id="reminder-phone" type="tel" inputMode="tel" placeholder="0803 123 4567" value={phone} onChange={(e) => setPhone(e.target.value)} />
        <p className="sb-help">A Nigerian number, such as 0803 123 4567.</p>
      </div>

      <div className="sb-field">
        <label htmlFor="reminder-time">Reminder time (Lagos)</label>
        <select id="reminder-time" value={hour} onChange={(e) => setHour(Number(e.target.value))}>
          {REMINDER_HOURS.map((h) => <option key={h} value={h}>{reminderTimeLabel(h)}</option>)}
        </select>
      </div>

      <div className="sb-field">
        <button
          type="button" role="switch" aria-checked={state.enabled} disabled={busy}
          className="sb-btn sb-btn-secondary" onClick={() => save(!state.enabled)}
        >
          {state.enabled ? "On: reminders are being sent" : "Off: turn the reminder on"}
        </button>
        <p className="sb-help">You'll get one WhatsApp message a day from SoloBiz. Turn this off any time, or reply STOP.</p>
      </div>

      <div className="sb-sheet-foot" style={{ justifyContent: "flex-start", flexWrap: "wrap" }}>
        <button type="button" className="sb-btn sb-btn-primary" disabled={busy} onClick={() => save(state.enabled)}>Save</button>
        <button type="button" className="sb-btn sb-btn-secondary" disabled={busy || !state.phone} onClick={sendTest}>Send me a test message</button>
      </div>

      {last && (
        <p className="sb-help">Last reminder: {last.local_date}, by {CHANNEL[last.channel] ?? last.channel} ({last.status}).</p>
      )}
      {message && <p className={message.tone === "error" ? "sb-error" : "sb-help"} role={message.tone === "error" ? "alert" : "status"}>{message.text}</p>}
    </section>
  );
}

const FORM_ACTION = "https://formspree.io/f/mdegqonp";

const FIELD_CLASS =
  "bg-panel-2 border-line-strong text-ink placeholder:text-ink-3 focus-visible:ring-ring/60 w-full rounded-lg border px-3 text-[13px] outline-none focus-visible:ring-2";

/**
 * A plain HTML form posted straight to Formspree (no fetch/AJAX: Formspree's reCAPTCHA
 * blocks AJAX submissions). The browser leaves the site for Formspree's confirmation page.
 * `_gotcha` is Formspree's honeypot field; real visitors never see or fill it.
 */
export function ContactForm() {
  return (
    <form
      action={FORM_ACTION}
      method="POST"
      aria-labelledby="contact-title"
      className="bg-panel border-line rounded-panel grid min-w-0 gap-4 border p-5 md:grid-cols-2"
    >
      <label className="flex flex-col gap-1.5">
        <span className="text-ink-2 text-xs">
          Name <span className="text-ink-3">(optional)</span>
        </span>
        <input type="text" name="name" autoComplete="name" className={`${FIELD_CLASS} h-10`} />
      </label>
      <label className="flex flex-col gap-1.5">
        <span className="text-ink-2 text-xs">
          Email or other contact <span className="text-ink-3">(optional)</span>
        </span>
        <input
          type="text"
          name="_replyto"
          autoComplete="email"
          placeholder="so a reply can reach you"
          className={`${FIELD_CLASS} h-10`}
        />
      </label>
      <label className="flex flex-col gap-1.5 md:col-span-2">
        <span className="text-ink-2 text-xs">Message</span>
        <textarea
          name="message"
          required
          rows={5}
          className={`${FIELD_CLASS} resize-y py-2.5 leading-relaxed`}
        />
      </label>
      <input
        type="text"
        name="_gotcha"
        tabIndex={-1}
        autoComplete="off"
        aria-hidden="true"
        className="hidden"
      />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 md:col-span-2">
        <button
          type="submit"
          className="bg-brand text-brand-ink focus-visible:ring-ring/60 rounded-lg px-5 py-2.5 text-[13px] font-semibold outline-none hover:opacity-90 focus-visible:ring-[3px]"
        >
          Send message
        </button>
        <p className="text-ink-3 text-xs">
          After sending you&apos;ll be taken to a confirmation page.
        </p>
      </div>
    </form>
  );
}

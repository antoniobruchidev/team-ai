/** `origin`: this page's address. From another device the command has to name it: a link for localhost opens nothing there. */
export default function LoginNeeded({ origin = window.location.origin }: { origin?: string }) {
  const here = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(origin)
  return (
    <div className="canvas login-needed">
      <div className="login-panel" data-testid="login-panel">
        <h2>Not signed in</h2>
        {here ? (
          <p>
            On the computer TeamAI runs on, run <code>teamai open</code>. In a copy of the repository, run{' '}
            <code>scripts/login.sh</code> and open the link it prints.
          </p>
        ) : (
          <p>
            In a browser that is signed in, open Settings → Devices → Connect phone and use that link here. With a
            terminal on the computer TeamAI runs on, in a copy of the repository, run{' '}
            <code>scripts/login.sh --remote --base {origin}</code> and open the link it prints within 10 minutes.
          </p>
        )}
        {here && <p>On a phone or another computer, scan the code of Settings → Devices → Connect phone.</p>}
        <p>A link from before an update or a sign-out no longer works.</p>
      </div>
    </div>
  )
}

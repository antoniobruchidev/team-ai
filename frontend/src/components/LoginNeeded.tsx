export default function LoginNeeded() {
  return (
    <div className="canvas login-needed">
      <div className="login-panel" data-testid="login-panel">
        <h2>Not signed in</h2>
        <p>
          On the computer TeamAI runs on, run <code>teamai open</code>. In a copy of the repository, run{' '}
          <code>scripts/login.sh</code> and open the link it prints.
        </p>
        <p>On a phone or another computer, scan the code of Settings → Devices → Connect phone.</p>
      </div>
    </div>
  )
}

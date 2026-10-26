export default function LoginNeeded() {
  return (
    <div className="canvas login-needed">
      <div className="login-panel" data-testid="login-panel">
        <h2>Not signed in</h2>
        <p>Run scripts/login.sh in the repo and open the URL it prints.</p>
      </div>
    </div>
  )
}

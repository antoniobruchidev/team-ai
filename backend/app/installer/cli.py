"""The `teamai` command, and the installer's steps in their order.

To add a step, add a line to STEPS; for `teamai setup` to offer it, its name must be in SETUP. To add
a command, add a line to COMMANDS."""
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import mac, phone, service, subscription, uninstall, upgrade, voice, vpn
from .service import COMMAND
from .state import Paths, State, env_set
from .system import Declined, SaysWhatNext, StepFailed, System, hold_lock

BUS_STARTED = "TEAMAI_BUS_STARTED"  # set by scripts/install.sh for the run that follows it
PROGRAM = Path(__file__).resolve().parents[3]  # the folder this program runs from


@dataclass
class Ctx:
    sys: System
    paths: Paths
    state: State


@dataclass(frozen=True)
class Step:
    name: str
    done: Callable[[Ctx], bool]  # from the computer's real state, not from the record alone
    run: Callable[[Ctx], None]
    needs_phone: bool = False
    every_version: bool = False  # an upgrade runs it when the new version finds it not done


@dataclass(frozen=True)
class Command:
    run: Callable[[Ctx], int]
    help: str = ""  # without it, the command is not listed
    locks: bool = True


# --- the steps ---

def _start(ctx: Ctx) -> None:
    """Also of one that runs, but not as it should. The person may put that off because of live work: then
    nothing is said of its sandbox, which it looks at only when it starts."""
    if ctx.state.restart_needed:
        if not service.restart_if_needed(ctx.sys, ctx.paths, ctx.state):
            return
    elif service.agree_to_stop(ctx.sys, ctx.paths):
        service.start(ctx.sys, ctx.paths)
    else:
        ctx.state.restart_needed = True
        ctx.sys.say("TeamAI goes on as it is. To restart it later, run: teamai setup")
        return
    ctx.state.version = service.installed_version(ctx.paths)  # only now: it has been healthy
    service.check_sandbox(ctx.sys, ctx.paths, ctx.state)


def _prepare_files(ctx: Ctx) -> None:
    uninstall.restore_settings(ctx)  # first: they bring their own .env
    service.prepare_files(ctx.paths)
    if names := service.other_copies(ctx.paths):
        ctx.state.restart_needed = True
        ctx.state.save()
        env_set(ctx.paths.app / ".env", dict.fromkeys(names))
        ctx.sys.say(f"Taken out of TeamAI's settings: {', '.join(names)}. On a Mac the Operator's programs start only in "
                    "a session apart from your desktop.")


STEPS: list[Step] = [
    Step("data folder and settings", lambda c: uninstall.settings_are_back(c.paths) and service.files_ready(c.paths),
         _prepare_files, every_version=True),
    Step("sandbox permissions and start at boot", lambda c: service.host_ready(),
         lambda c: service.prepare_host(c.sys, c.paths, c.state), every_version=True),
    Step("TeamAI running", lambda c: service.is_current(c.sys, c.paths, c.state), _start, every_version=True),
    Step("the teamai command", lambda c: service.command_ready(c.paths),
         lambda c: service.install_command(c.sys, c.paths), every_version=True),
    Step("subscription", subscription.done, subscription.run),
    Step("phone", vpn.done, vpn.run, needs_phone=True),
    Step("voice", voice.done, voice.run, needs_phone=True),
    Step("password", phone.password_done, phone.password, needs_phone=True),
    Step("pairing", phone.pairing_done, phone.pair, needs_phone=True),
    Step("finish", phone.finish_done, phone.finish),
]

if mac.HERE:  # it has neither: the sandbox needs no permission, and TeamAI starts at the login
    STEPS = [step for step in STEPS if step.name != "sandbox permissions and start at boot"]

# The names of the steps that `teamai setup` offers, once they are in STEPS.
SETUP = {
    "subscription": "Claude or Codex for the Operator",
    "phone": "TeamAI on your phone",
    "voice": "Voice commands",
    "password": "The terminal password",
    "pairing": "Pair a phone",
}


# --- the commands ---

def _install(ctx: Ctx) -> int:
    if PROGRAM.resolve() == ctx.paths.next.resolve():
        if not ctx.paths.app.exists():
            raise StepFailed(f"There is no TeamAI in {ctx.paths.app} to upgrade.")
        upgrade.upgrade(ctx, service.installed_version(ctx.paths, ctx.paths.next))
        return 0
    uninstall.forget_the_rest(ctx.sys, ctx.paths)
    version, was_finished, ran = service.installed_version(ctx.paths), ctx.state.finished, []
    if os.environ.pop(BUS_STARTED, ""):  # TeamAI looks for its sandbox, which needs the bus, only when it starts
        ctx.state.restart_needed = True
    ctx.state.save()  # from here on, a stopped install is known as the installer's own
    left_out = False
    for step in STEPS:
        if step.needs_phone and not _uses_phone(ctx):
            continue
        if step.needs_phone and step.name != "phone" and vpn.SKIPPED in ctx.state.skipped:
            if not left_out:
                _tell_what_waits_for_the_phone(ctx)
            left_out = True
            continue
        if step.name == "pairing":  # one restart for what voice and the password changed
            service.restart_if_needed(ctx.sys, ctx.paths, ctx.state)
            voice.test_from_teamai(ctx, ask="voice" in ran)
        if step.name == "subscription" and subscription.repair(ctx):
            ran.append("repair")
        try:
            done = step.done(ctx)
        except Declined:
            if not was_finished:
                raise
            ctx.sys.say(f"Not checked, because you did not allow it: {step.name}.")
            done = True  # all was set up, and nothing says that it is not any more
        if done:
            if not was_finished:
                state = "Left for later" if step.name in ctx.state.skipped else "Already done"
                ctx.sys.say(f"{state}: {step.name}.")
            continue
        _run(ctx, step)
        ran.append(step.name)
    ctx.state.finished = True
    ctx.state.save()
    if was_finished and not ran:
        ctx.sys.say(f"TeamAI {version} is already installed. To change a part of it, run: teamai setup")
    elif "finish" in ran:  # its summary has said that TeamAI is installed
        ctx.sys.say("To open TeamAI later, run: teamai open")
    else:
        ctx.sys.say(f"TeamAI {version} is installed. To open it, run: teamai open")
    return 0


def _tell_what_waits_for_the_phone(ctx: Ctx) -> None:
    waiting = [SETUP.get(step.name, step.name) for step in STEPS
               if step.needs_phone and step.name != "phone" and not step.done(ctx)]
    if waiting:
        ctx.sys.say(f"These are left out, because this computer cannot be reached from a phone yet: {', '.join(waiting)}. "
                    f"To set them up, run `teamai setup` and choose first: {SETUP['phone']}")


def _run(ctx: Ctx, step: Step) -> None:
    try:
        step.run(ctx)
    finally:
        ctx.state.save()  # also what a step did before it stopped


def _recover(ctx: Ctx) -> int:
    upgrade.recover(ctx)
    return 0


def _finish_upgrade(ctx: Ctx) -> int:
    """The new version's part of an upgrade, once it has been healthy. It never goes back: what fails
    here is told, and done again later."""
    journal = upgrade.read_journal(ctx.paths)
    if journal is None or journal.phase != upgrade.HEALTHY:
        raise StepFailed("There is no upgrade to finish.")
    ctx.sys.log_may_fail = True
    # It has started since the last change of .env.
    ctx.state.version, ctx.state.restart_needed = service.installed_version(ctx.paths), False
    ctx.state.save()
    for step in STEPS:
        if step.every_version:
            try:
                if not step.done(ctx):
                    _run(ctx, step)
            except (StepFailed, Declined, OSError) as error:
                ctx.sys.say(f"The new version stays, but this part is not done: {step.name}. {error}\n"
                            f"To finish it, run: {COMMAND}")
    _set_up_operator_again(ctx, journal)
    if mac.HERE:
        voice.after_upgrade(ctx)
    upgrade.clean_up(ctx.sys, ctx.paths, journal)
    if mac.HERE and (not ctx.state.agents or not subscription.needs_repair(ctx.state)):
        mac.delete_other_pythons(ctx.paths.root)  # nothing uses them any more
    ctx.sys.say(f"TeamAI was upgraded from {journal.old} to {journal.new}.")
    return 0 if ctx.state.finished else _install(ctx)


def _set_up_operator_again(ctx: Ctx, journal: upgrade.Journal) -> None:
    state = ctx.state
    repair = subscription.needs_repair(state)
    if not state.agents or subscription.SKIPPED in state.skipped and not repair:
        return
    if not (journal.operator_setup or state.setup_pending or repair or _claude_changed(state)):
        return
    ctx.sys.say("The new version sets up the Operator's user again.")
    try:
        subscription.operator_setup(ctx.sys, ctx.paths, state)
        upgrade.operator_is_set_up(ctx.paths, journal)
    except (StepFailed, Declined, OSError) as error:
        if subscription.SKIPPED not in state.skipped:
            state.skipped.append(subscription.SKIPPED)
        state.save()
        ctx.sys.say(f"The new version stays, but the Operator's user was not set up for it: {error}\n"
                    "The Operator may not start until that is done. To do it, run: teamai setup")


def _claude_changed(state: State) -> bool:
    """Whether the person has another Claude Code than the one the Operator's was copied from."""
    try:
        return "claude" in state.agents and subscription.claude_program() not in ("", state.claude_copied)
    except OSError:
        return False


def _uses_phone(ctx: Ctx) -> bool:
    if not ctx.state.phone:
        ctx.state.phone = "yes" if ctx.sys.yes("Will you use TeamAI from a phone?", default=False) else "no"
        ctx.state.save()
    return ctx.state.phone == "yes"


def _setup(ctx: Ctx) -> int:
    if not ctx.state.version:
        raise SaysWhatNext(f"TeamAI is not fully installed yet. To go on, run: {COMMAND}")
    steps = {step.name: step for step in STEPS if step.name in SETUP}
    if not steps:
        ctx.sys.say("There is nothing to set up in this version.")
        return 0
    if "subscription" in steps:
        try:
            subscription.repair(ctx)
        except (StepFailed, Declined, OSError) as error:
            ctx.sys.say(f"The Operator's user was not set up again: {error}\nThe Operator may start without its tools "
                        "until that is done. To do it, run `teamai setup` again.")
    put_off = ctx.state.restart_needed
    while True:
        options = [(name, SETUP[name] + (" (skipped)" if name in ctx.state.skipped else "")) for name in steps]
        name = ctx.sys.choose("What do you want to set up?", [*options, ("nothing", "Nothing else")], "nothing")
        if name == "nothing":
            if put_off and not ctx.sys.put_off:
                service.restart_if_needed(ctx.sys, ctx.paths, ctx.state)
            return 0
        ctx.sys.put_off = False  # what they choose now may need it more
        if steps[name].needs_phone:
            ctx.state.phone = "yes"
        if name == "pairing":  # it needs TeamAI with its new settings
            service.restart_if_needed(ctx.sys, ctx.paths, ctx.state)
        _run(ctx, steps[name])
        if name in ("voice", "password"):  # these leave the restart to their caller
            service.restart_if_needed(ctx.sys, ctx.paths, ctx.state)
            voice.test_from_teamai(ctx, ask=name == "voice")


def _open(ctx: Ctx) -> int:
    phone.open_signed_in(ctx)
    return 0


def _status(ctx: Ctx) -> int:
    """0 when TeamAI runs: the installer's own service, not another TeamAI on the port."""
    running = service.is_running(ctx.sys)
    sandbox = "not known while TeamAI is stopped"
    if running:
        try:
            sandbox = service.sandbox_problem(ctx.paths) or "works"
        except StepFailed as error:
            running, sandbox = False, f"not known: {error}"
    elif service.port_is_taken(ctx.sys):
        ctx.sys.say(service.PORT_TAKEN)
    ctx.sys.say(f"TeamAI {service.installed_version(ctx.paths)}\n"
                f"Running: {'yes' if running else 'no'}\n"
                f"Sandbox: {sandbox}\n"
                f"Phone address: {vpn.served_address(ctx) or 'not set up'}")
    return 0 if running else 1


def _uninstall(ctx: Ctx) -> int:
    uninstall.uninstall(ctx)
    return 0


COMMANDS: dict[str, Command] = {
    "open": Command(_open, "opens TeamAI, signed in", locks=False),
    "setup": Command(_setup, "sets up or changes a part: subscription, phone, voice, password, pairing"),
    "status": Command(_status, "shows the version, and whether TeamAI and its sandbox work", locks=False),
    "uninstall": Command(_uninstall, "removes TeamAI and keeps your data"),
    "install": Command(_install),
    "recover": Command(_recover),
    "finish-upgrade": Command(_finish_upgrade),
}


def main(argv: list[str], sys: System | None = None, paths: Paths | None = None) -> int:
    paths = paths or Paths.default()
    sys = sys or System(paths.log)
    try:
        if len(argv) != 1 or argv[0] not in COMMANDS:
            sys.say("\n".join(f"teamai {name:<10} {c.help}" for name, c in COMMANDS.items() if c.help))
            return 0 if argv in (["-h"], ["--help"], ["help"]) else 2
        command = COMMANDS[argv[0]]
        if command.locks:
            hold_lock(Path.home())
        interrupted = paths.journal.exists()
        if interrupted and command.locks and argv[0] not in ("recover", "finish-upgrade"):
            raise SaysWhatNext(f"An upgrade was interrupted, and has to be put right first. To do it, run:\n  {COMMAND}")
        state = State.load(paths)
        # `recover` may find the record's folder on its way back.
        if not interrupted and not state.path.exists() and (argv[0] != "install" or paths.config.exists()):
            raise SaysWhatNext("There is no TeamAI from this installer in your account. One that was set up by "
                               "hand is left alone.")
        ctx = Ctx(sys, paths, state)
        if command.locks and argv[0] != "uninstall":
            uninstall.give_up(ctx)
        return command.run(ctx)
    except KeyboardInterrupt:
        _tell(sys, f"\nStopped.{_how_to_go_on(argv[0])}")
        return 130
    except Declined as declined:
        _tell(sys, f"Stopped, because this was not allowed to run: {declined}{_how_to_go_on(argv[0])}")
    except (StepFailed, OSError) as error:
        _tell(sys, f"{error}{'' if isinstance(error, SaysWhatNext) else _how_to_go_on(argv[0])}")
    return 1


def _how_to_go_on(command: str) -> str:
    again = {"install": COMMAND, "recover": COMMAND, "finish-upgrade": COMMAND, "setup": "teamai setup"}.get(command)
    return f"\nTo continue, run the same command again:\n  {again}" if again else ""


def _tell(sys: System, text: str) -> None:
    try:
        sys.say(text)
    except StepFailed:
        pass  # the log cannot be written; the terminal has shown it

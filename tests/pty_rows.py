"""Game-owned live witnesses, using lair's pty and restore checks unchanged.

Rows that do not test the music pass --mute (cb03): a sound-on start spends
about a second rendering the WAVs before the terminal opens, and keys typed
in that second sit in the canonical line discipline. The sound rows below
start the game with music on deliberately."""
import os
from pathlib import Path
import subprocess
import tempfile


def fresh_save(root):
    """Give fresh-journey rows their own state, preserving all prior saves.

    Compatibility rows deliberately use committed fixtures instead.
    """
    directory = Path(tempfile.mkdtemp(prefix='journey-', dir=root))
    directory.chmod(0o755)  # CI uploads container-written evidence as another uid.
    return directory / 'journey.save'


def den_keys(binary, ctx):
    home = Path(ctx.ROOT) / 'target' / 'pty' / 'home'
    home.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(home)
    s = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(home)), '--tier', 'plain', '--mute', '--no-title'], 24, 80, env)
    s.type(b'?', settle=.15)
    s.type(b'r', settle=.2)
    s.type(b'12345', settle=.2)
    s.type(b'\x1b', settle=.2)
    s.type(b'\t', settle=.2)
    s.type(b'\x1b', settle=.2)
    s.type(b'q')
    s.finish()
    problems = []
    ctx.common_checks(s, 0, problems)
    if b'a den ahead' not in s.out:
        problems.append('the den was not marked before resting')
    if b'The hollow log' not in s.out:
        problems.append('rest never drew the den')
    if b'ended by the quit key' not in s.err:
        problems.append('Esc quit instead of releasing')
    return s, problems


def death_agree(binary, ctx):
    root = Path(ctx.ROOT)
    home = root / 'target' / 'pty' / 'home'
    home.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(home)
    case = root / 'tests' / 'cases' / 'death-recovery.pk'
    s = ctx.Session([binary, '--replay', str(case), '--ticks', '120', '--tier', 'plain', '--no-truecolor'], 24, 80, env)
    s.finish()
    problems = []
    ctx.common_checks(s, 0, problems)
    dest = root / 'target' / 'pty' / 'death-agree'
    dest.mkdir(parents=True, exist_ok=True)
    cap = dest / 'capture.bin'
    cap.write_bytes(s.out)
    applied = subprocess.run([binary, '--apply', str(cap), '--size', '80x24'], capture_output=True, check=True)
    subprocess.run([binary, '--headless', '--script', str(case), '--frames', '120', '--every', '120', '--tier', 'plain', '--dump', str(dest)], check=True)
    text, sty, _ = applied.stdout.decode().split('--\n')
    if text != (dest / 'final.txt').read_text() or sty != (dest / 'final.sty').read_text():
        problems.append('death and recovery differ between live and headless paths')
    return s, problems

def archive_failure(binary, ctx):
    root = Path(ctx.ROOT)
    dest = root / 'target' / 'pty'
    dest.mkdir(parents=True, exist_ok=True)
    invalid = dest / 'archive-not-a-directory'
    invalid.write_text('fixture')
    s = ctx.Session([binary, '--replay', str(root / 'tests/cases/death-recovery.pk'),
                     '--ghost-dir', str(invalid), '--ticks', '120'], 24, 80, ctx.env_for())
    s.finish()
    problems = []
    ctx.common_checks(s, 2, problems)
    if b'failed death archive' not in s.err:
        problems.append('archive failure was not reported after restoring the terminal')
    return s, problems

ROWS = {'den-keys': den_keys, 'death-agree': death_agree, 'archive-failure': archive_failure}


class FeelDelivery(AssertionError):
    """The game never traced the tick an injection waited for."""


def feel_rows(session):
    """The session's traced ticks, parsed once each: only the lines the
    game wrote since the last call (under a stalled CPU, re-reading the
    whole trace every poll was the injector's own delay)."""
    import re
    state = FEEL_ROWS.setdefault(id(session), [session, 0, []])
    _, done, rows = state
    err = session.err
    end = err.rfind(b'\n') + 1
    if end > done:
        for line in err[done:end].decode(errors='replace').splitlines():
            if line.startswith('trace tick '):
                rows.append({k: int(v) for k, v in re.findall(r'(\w+) (-?\d+)', line)})
        state[1] = end
    return rows


FEEL_ROWS = {}

# `sim.combo_duration`: a strike's request window is its ages 1..11 (the
# first) and 1..13 (the second); a legacy Space read within two ticks of
# the last is a repeat (`sim`'s bite_key_tick), so a link is pressed once
# the trace shows the strike's second tick and read at its third or later.
# A press read up to six ticks after a strike ends still continues the
# combo (`combo_until`); a fresh combo waits that grace out.
FEEL_COMBO_ATTEMPTS = 8
FEEL_COMBO_GRACE = 6


def feel_combo_once(session):
    """One live three-strike combo by legacy presses, each paced on the
    trace. True when strike 3 began. False when a link was read only after
    its strike and its grace had ended: under a stalled CPU the game steps
    every due tick at one wake and reads input only at the first (cb19 saw
    38 ticks stepped in half a millisecond on a Linux host beside eight busy loops),
    so a window can pass with no byte readable in it. A link read inside its
    window (or its grace) that does not chain is never retried: its strike
    never comes and the row fails by name."""
    at = feel_send(session, b'\x1b[C ', 'the first press')
    for strike in (1, 2):
        begun = feel_until(session, lambda r: r['tick'] >= at and r['action'] == 1
                           and r['combo'] == strike, 'with strike ' + str(strike))['tick']
        feel_until(session, lambda r: r['tick'] >= begun + 2, 'two ticks into strike ' + str(strike))
        at = feel_send(session, b' ', 'press ' + str(strike + 1))
        rows = feel_rows(session)
        ended = any(begun < r['tick'] < at and r['action'] != 1 for r in rows)
        read = next(r for r in rows if r['tick'] == at)
        if ended and not (read['action'] == 1 and read['combo'] == strike + 1):
            return False
    feel_until(session, lambda r: r['tick'] >= at and r['action'] == 1 and r['combo'] == 3,
               'with strike 3')
    return True


def feel_combo_rest(session, full):
    """After a lost combo: the cub idle, the combo's grace past (a press
    inside it would continue the old combo, not begin strike 1) and its
    stamina back to `full`."""
    after = feel_rows(session)[-1]['tick']
    idle = feel_until(session, lambda r: r['tick'] > after and r['action'] == 0,
                      'idle after the lost combo')['tick']
    feel_until(session, lambda r: r['tick'] >= idle + FEEL_COMBO_GRACE and r['action'] == 0
               and r['stamina'] >= full, 'rested past the combo grace')


def feel_until(session, predicate, what, timeout=20):
    """The first traced tick that satisfies `predicate`, waiting on the
    game's own trace (cb19, cub#90), never on wall-clock settles."""
    import time
    deadline = time.monotonic() + timeout
    while True:
        row = next((r for r in feel_rows(session) if predicate(r)), None)
        if row is not None:
            return row
        if time.monotonic() >= deadline or session.eof:
            raise FeelDelivery('no traced tick ' + what)
        session.pump(.005)


def feel_send(session, data, what):
    """Write `data` after the newest traced tick, then wait for the tick
    that consumed it (bytes read and keys applied, cb11's acknowledgement);
    returns that tick."""
    rows = feel_rows(session)
    before = rows[-1]['tick'] if rows else 0
    session.type(data, settle=0)
    return feel_until(session, lambda r: r['tick'] > before and r.get('in', 0) > 0
                      and r.get('keys', 0) > 0, what + ' consumed')['tick']


def feel_open(session):
    """The opening skipped by `?` and the skip's tick past, so the next
    write is play's, never the scene's (cub#90: the nightly's plain-e
    trace read the skip, the arrow and Space in one tick, and the scene
    swallowed the Space)."""
    feel_until(session, lambda r: True, 'at all')
    skipped = feel_send(session, b'?', 'the skip')
    return feel_until(session, lambda r: r['tick'] >= skipped and r['scene'] == 0,
                      'with the opening over')['tick']


def feel_controls(binary, ctx):
    """Real decoder/loop path; injected bytes are not physical-key measurements.

    Every injection waits on the game's own trace (cb19, cub#90), as cb11's
    tick-paced rows do: the skip consumed and the opening over before the
    chord, the chord's tick before its action is read, each combo press
    once the strike before it has begun."""
    import re
    root = Path(ctx.ROOT) / 'target' / 'pty' / 'feel'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    problems = []
    arrows = [('n', b'\x1b[A', 0), ('ne', b'\x1b[A\x1b[C', 32),
              ('e', b'\x1b[C', 64), ('se', b'\x1b[B\x1b[C', 96),
              ('s', b'\x1b[B', 128), ('sw', b'\x1b[B\x1b[D', 160),
              ('w', b'\x1b[D', 192), ('nw', b'\x1b[A\x1b[D', 224),
              ('lock-empty', b'\x1b[D\t', 192)]

    def run(tier, name, drive):
        session = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(root)), '--tier', tier, '--trace', '--mute', '--no-title'], 24, 80, env)
        try:
            drive(session)
        except FeelDelivery as error:
            problems.append(tier + ' ' + name + ': DELIVERY ' + str(error))
        finally:
            session.type(b'q', settle=0)
            session.finish()
        ctx.common_checks(session, 0, problems)
        (root / (tier + '-' + name + '.trace')).write_bytes(session.err)
        return session

    for tier in ('rich', 'plain'):
        for name, chord, aim in arrows:
            def aimed(session):
                feel_open(session)
                at = feel_send(session, chord + b' ', 'the chord')
                feel_until(session, lambda r: r['tick'] >= at and r['action'] == 1, 'with the bite begun')
            session = run(tier, name, aimed)
            if not re.search(rb'action 1 aim ' + str(aim).encode() + rb' combo 1', session.err):
                problems.append(tier + ' ' + name + ' did not commit the injected aim')

        def combo(session):
            feel_open(session)
            full = feel_rows(session)[-1]['stamina']
            for attempt in range(FEEL_COMBO_ATTEMPTS):
                if feel_combo_once(session):
                    return
                # A link was read after its strike and grace ended (the
                # stall's burst): play the combo again from its first press
                # once the cub is idle, rested and past the grace.
                feel_combo_rest(session, full)
            raise FeelDelivery('every combo attempt read a link after its strike ended')
        session = run(tier, 'combo', combo)
        for hit in (1, 2, 3):
            if not re.search(rb'action 1 aim 64 combo ' + str(hit).encode(), session.err):
                problems.append(tier + ' live combo missing ' + str(hit))

        def heavy(session):
            feel_open(session)
            at = feel_send(session, b'\x1b[Cs', 'the heavy')
            feel_until(session, lambda r: r['tick'] >= at and r['action'] == 7, 'with the heavy begun')
        session = run(tier, 'heavy', heavy)
        if not re.search(rb'action 7 aim 64 combo 0', session.err):
            problems.append(tier + ' s did not start heavy')
    return session, problems

ROWS['feel-controls'] = feel_controls


def pending_save(binary, ctx):
    """q and a typed 03 each cut a real staged write before its rename."""
    root = Path(ctx.ROOT) / 'target/pty/save-cancel'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    for name, ending in [('quit', b'q'), ('interrupt', b'\x03')]:
        path = root / (name + '.save')
        path.unlink(missing_ok=True)
        stage = Path(str(path) + '.pending')
        stage.unlink(missing_ok=True)
        subprocess.run([binary, '--headless', '--save', str(path), '--frames', '1',
                        '--dump', str(root / (name + '-initial'))], check=True)
        before = path.read_bytes()
        session = ctx.Session([binary, '--save', str(path), '--save-delay', '60',
                               '--tier', 'plain', '--mute', '--no-title'], 24, 80, ctx.env_for())
        session.type(b'?', settle=.25)
        if not stage.is_file():
            problems.append(name + ': no pending write existed before the exit')
        session.type(ending)
        session.finish()
        ctx.common_checks(session, 0, problems)
        if path.read_bytes() != before or stage.exists():
            problems.append(name + ': previous save changed or owned stage survived')
        if b'pending save cancelled' not in session.err:
            problems.append(name + ': cancellation was not reported')
    return session, problems


def save_failure(binary, ctx):
    root = Path(ctx.ROOT) / 'target/pty/save-error'
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'journey.save'
    path.unlink(missing_ok=True)
    stage = Path(str(path) + '.pending')
    stage.unlink(missing_ok=True)
    subprocess.run([binary, '--headless', '--save', str(path), '--frames', '1',
                    '--dump', str(root / 'initial')], check=True)
    before = path.read_bytes()
    stage.write_bytes(b'another writer owns this stage')
    session = ctx.Session([binary, '--save', str(path), '--tier', 'plain', '--mute', '--no-title'],
                          24, 80, ctx.env_for())
    session.type(b'?', settle=.2)
    session.finish()
    problems = []
    ctx.common_checks(session, 2, problems)
    if b'save_busy' not in session.err or path.read_bytes() != before:
        problems.append('failed staged save was not named or damaged previous save')
    if stage.read_bytes() != b'another writer owns this stage':
        problems.append('another writer stage was removed or overwritten')
    stage.unlink()
    return session, problems


def resumed_record(binary, ctx):
    """A resumed game records its initial journey; playback needs no save."""
    import re
    root = Path(ctx.ROOT) / 'target/pty/resumed-record'
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'journey.save'
    path.unlink(missing_ok=True)
    case = Path(ctx.ROOT) / 'tests/cases/world-den.pk'
    frames = re.search(r'# frames (\d+)', case.read_text())[1]
    subprocess.run([binary, '--headless', '--script', str(case), '--save', str(path),
                    '--frames', frames, '--every', frames, '--dump', str(root / 'initial')], check=True)
    record = root / 'resumed.pk'
    session = ctx.Session([binary, '--save', str(path), '--record', str(record),
                           '--tier', 'plain', '--no-truecolor', '--ticks', '30', '--mute', '--no-title'],
                          24, 80, ctx.env_for())
    session.type(b'?', settle=.2)
    session.finish()
    problems = []
    ctx.common_checks(session, 0, problems)
    if 'journey 8' not in record.read_text():
        problems.append('resumed recording lacks initial journey')
    cap = root / 'capture.bin'
    cap.write_bytes(session.out)
    applied = subprocess.run([binary, '--apply', str(cap), '--size', '80x24'], capture_output=True, check=True)
    subprocess.run([binary, '--headless', '--script', str(record), '--frames', '30',
                    '--every', '30', '--tier', 'plain', '--dump', str(root / 'replayed')], check=True)
    text, sty, _ = applied.stdout.decode().split('--\n')
    if text != (root / 'replayed/final.txt').read_text() or sty != (root / 'replayed/final.sty').read_text():
        problems.append('resumed recording differs from live frame without the save file')
    return session, problems


ROWS.update({'pending-save': pending_save, 'save-failure': save_failure,
             'resumed-record': resumed_record})


def _sound_session(binary, ctx, args, env_extra=None, keys=b'q', settle=1.2):
    import time
    root = Path(ctx.ROOT) / 'target/pty/sound'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    if env_extra:
        env.update(env_extra)
    sound_dir = root / 'wavs'
    s = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(root)),
                     '--sound-dir', str(sound_dir), '--tier', 'plain', '--no-title'] + args, 24, 80, env)
    # WAV preparation and the backend probe precede alternate-screen entry.
    # Native preparation can outlast the constructor's fixed settling time.
    deadline = time.monotonic() + 15
    while b'\x1b[?1049h' not in s.out and not s.eof and time.monotonic() < deadline:
        s.pump(.02)
    s.pump(settle)
    players = subprocess.run(['ps', '-axo', 'ppid=,comm='], capture_output=True, text=True).stdout
    mine = [l for l in players.splitlines() if l.split()[0] == str(s.job)]
    wavs = sorted(p.name for p in sound_dir.glob('*.wav')) if sound_dir.exists() else []
    s.type(keys)
    s.finish()
    after = subprocess.run(['ps', '-axo', 'ppid=,comm='], capture_output=True, text=True).stdout
    left = [l for l in after.splitlines() if l.split()[0] == str(s.job)]
    return s, mine, wavs, left, sound_dir


def sound_live(binary, ctx):
    """Sound on (cb03): the parts render to WAVs under --sound-dir, the
    backend is probed before the terminal, and on macOS the title plays
    through /usr/bin/afplay, a child of the game that is gone with it; on
    Linux without paplay the refusal is named once and the WAVs are the sink."""
    import sys
    s, mine, wavs, left, sound_dir = _sound_session(binary, ctx, [])
    problems = []
    ctx.common_checks(s, 0, problems)
    # Every part and the silence (cb03's eleven, cb17's fourteen).
    want = sorted(n + '.wav' for n in [
        'title', 'shingle', 'bramblehold', 'larkmeadow', 'boss-boar', 'boss-lynx', 'boss-elk',
        'boss-alpha', 'den', 'death', 'crack', 'cinderwick', 'stand', 'burn', 'teeth',
        'underteeth', 'mere', 'shallows', 'hush', 'howe', 'gravehollow', 'moonford', 'reveal',
        'crossing', 'walk', 'silence'])
    if wavs != want:
        problems.append('the WAVs under --sound-dir during the run: %r' % wavs)
    if sound_dir.exists() and list(sound_dir.glob('*.wav')):
        problems.append('WAVs left behind after the exit')
    if b'sound on backend' not in s.err:
        problems.append('the closing line does not report the sound: %r' % s.err[-300:])
    if sys.platform == 'darwin':
        if not any('afplay' in l for l in mine):
            problems.append('no afplay child of the game while it ran: %r' % mine)
        if b'answers 1' not in s.err or b'cue title' not in s.err:
            problems.append('afplay did not answer the probe or the title was not cued: %r' % s.err[-300:])
    else:
        if s.err.count(b'player_missing: paplay') != 1:
            problems.append('paplay missing was not named exactly once: %r' % s.err[-300:])
        if b'answers 0' not in s.err:
            problems.append('a missing player must leave the sink silent')
    if left:
        problems.append('a player child outlived the game: %r' % left)
    s.evidence = 'children during the run %r; %d WAVs' % ([l.split()[1] for l in mine], len(wavs))
    return s, problems


def sound_oss(binary, ctx):
    """CUB_SOUND_BACKEND=oss: the engine's OSS stub refuses by name before
    the terminal is entered; the game plays on in silence."""
    s, mine, wavs, left, _ = _sound_session(binary, ctx, [], {'CUB_SOUND_BACKEND': 'oss'}, settle=.8)
    problems = []
    ctx.common_checks(s, 0, problems)
    if s.err.count(b'oss_ioctl_unsupported') != 1:
        problems.append('the OSS stub was not refused by name exactly once: %r' % s.err[-300:])
    if b'backend oss answers 0' not in s.err:
        problems.append('the closing line does not name the silent oss backend')
    if mine or left:
        problems.append('a player child under the oss backend: %r %r' % (mine, left))
    return s, problems


def sound_mute(binary, ctx):
    """--mute and CUB_SOUND=0: no WAV written, no child, no probe."""
    problems = []
    for args, env in (['--mute'], None), ([], {'CUB_SOUND': '0'}):
        s, mine, wavs, left, sound_dir = _sound_session(binary, ctx, args, env, settle=.5)
        ctx.common_checks(s, 0, problems)
        if wavs or mine or left:
            problems.append('muted, yet %r %r %r' % (wavs, mine, left))
        if b'sound off' not in s.err:
            problems.append('the closing line does not say the sound is off: %r' % s.err[-200:])
    return s, problems


def mute_key(binary, ctx):
    """m during play: the music stops (the child ends) and m again cues the
    scene's part afresh; the key is recorded like every key."""
    import re
    import sys
    import time
    root = Path(ctx.ROOT) / 'target/pty/sound'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    record = root / 'mute.pk'
    save = root / 'mute.save'
    save.unlink(missing_ok=True)
    setup = root / 'mute-setup.pk'
    setup.write_text('pk 1\nseed 7\ntier plain\nsize 80x24\nt 0 opening 1\nt 0 skip\n')
    subprocess.run([binary, '--headless', '--script', str(setup), '--frames', '1',
                    '--save', str(save), '--dump', str(root / 'mute-setup')],
                   env=env, check=True, capture_output=True)
    s = ctx.Session([binary, '--seed', '7', '--save', str(save), '--sound-dir',
                     str(root / 'wavs-m'), '--record', str(record), '--tier', 'plain',
                     '--no-title', '--trace', '--ticks', '300'], 24, 80, env)
    # WAV preparation and keyboard negotiation precede the loop. A fixed
    # sleep can put the first m at tick zero, suppressing the initial cue.
    # Trace follows score.step: await an actual playing tick, not wall time.
    deadline = time.monotonic() + 10
    ready = False
    while not s.eof and time.monotonic() < deadline:
        if re.search(rb'^trace tick [1-9][0-9]* .* scene 0 .*\n', s.err, re.M):
            ready = True
            break
        s.pump(.02)
    initial = []
    if ready and sys.platform == 'darwin':
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            players = subprocess.run(['ps', '-axo', 'ppid=,comm='], capture_output=True, text=True).stdout
            initial = [l for l in players.splitlines() if l.split()[0] == str(s.job)]
            if any('afplay' in l for l in initial):
                break
            s.pump(.02)
    s.type(b'm', settle=.6)
    players = subprocess.run(['ps', '-axo', 'ppid=,comm='], capture_output=True, text=True).stdout
    muted = [l for l in players.splitlines() if l.split()[0] == str(s.job)]
    s.type(b'm', settle=.6)
    s.type(b'q')
    s.finish()
    problems = []
    ctx.common_checks(s, 0, problems)
    if not ready:
        problems.append('no playing tick before the mute readiness deadline')
    ticks = [int(t) for t in re.findall(r'^t (\d+) mute$', record.read_text(), re.M)]
    if len(ticks) != 2 or not (0 < ticks[0] < ticks[1]):
        problems.append('expected two ordered mute keys after tick zero: %r' % ticks)
    states = trace_states(s)
    if not states or any(v['scene'] != 0 for v in states):
        problems.append('mute witness did not remain in the playing scene')
    if sys.platform == 'darwin':
        if not any('afplay' in l for l in initial):
            problems.append('no initial afplay child before the first m: %r' % initial)
        if any('afplay' in l for l in muted):
            problems.append('afplay still ran while muted: %r' % muted)
        if b'starts 2 ' not in s.err:
            problems.append('the second m did not cue the part afresh: %r' % s.err[-300:])
    return s, problems


ROWS.update({'sound-live': sound_live, 'sound-oss': sound_oss, 'sound-mute': sound_mute, 'mute-key': mute_key})
def title(binary, ctx):
    """The title retains its silhouettes and demo; a key opens the fire menu.
    Historical --no-title still starts directly in play.
    """
    import re
    root = Path(ctx.ROOT) / 'target/pty/title'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    problems = []
    session = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(root)), '--tier', 'plain', '--trace', '--mute'], 24, 80, env)
    session.pump(0.5)
    session.type(b'x', settle=.4)
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    (root / 'title.trace').write_bytes(session.err)
    for text in (b'any key begins', b'Old Snag', b'Whisper', b'Alder', b'Ashgrim', b'z parry'):
        if text not in session.out:
            problems.append('title lacks %r' % text)
    if not re.search(rb'trace tick \d+ .* scene 2 ', session.err):
        problems.append('no title scene in the trace')
    if not re.search(rb'trace tick \d+ menu 0 .* scene 0 ', session.err):
        problems.append('a key did not reach the fire menu')
    session = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(root)), '--tier', 'plain', '--trace', '--mute', '--no-title'], 24, 80, env)
    session.pump(0.4)
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    if b'any key begins' in session.out or re.search(rb'scene 2 ', session.err):
        problems.append('--no-title still drew the title')
    return session, problems


def title_demo(binary, ctx):
    """Ten idle seconds on the title start the committed demo replay."""
    import re
    root = Path(ctx.ROOT) / 'target/pty/title-demo'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    problems = []
    session = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(root)), '--tier', 'plain', '--trace', '--mute'], 24, 80, env)
    session.pump(11.5)
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    (root / 'title-demo.trace').write_bytes(session.err)
    if re.search(rb'trace tick (\d|[1-9]\d|[12]\d\d) .* demo 1 ', session.err):
        problems.append('the demo played before the idle time')
    if not re.search(rb'trace tick 3[1-9]\d .* scene 2 demo 1 ', session.err):
        problems.append('no demo after ten idle seconds on the title')
    return session, problems


ROWS.update({'title': title, 'title-demo': title_demo})



def sprint_live(binary, ctx):
    """Actual repeated Ctrl+arrow bytes drain stamina; Space chooses the snapping attack."""
    import re
    root = Path(ctx.ROOT) / 'target/pty/cb03a'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    s = ctx.Session([binary, '--seed', '7', '--save', str(fresh_save(root)),
                     '--trace', '--mute', '--no-title', '--tier', 'plain'], 24, 80, env)
    s.type(b'?', settle=.15)
    for _ in range(12):
        s.type(b'\x1b[1;5C', settle=.09)
    s.type(b' ', settle=.2)
    s.type(b'q')
    s.finish()
    problems = []
    ctx.common_checks(s, 0, problems)
    values = [int(m[0]) for m in re.findall(rb'stamina (\d+) sprint (1)', s.err)]
    if len(values) < 2 or min(values) >= max(values):
        problems.append('held sprint did not visibly drain stamina')
    if not re.search(rb'action 8 aim ', s.err):
        problems.append('Space while sprinting never became the snapping attack')
    if b'a den ahead' not in s.out:
        problems.append('entry den was not discoverable')
    return s, problems


def sprint_lands(binary, ctx):
    """Replay ordinary keys through the live loop and require the actual hit."""
    import re
    root = Path(ctx.ROOT)
    case = root / 'tests/cases/sprint-hit.pk'
    ticks = re.search(r'# frames (\d+)', case.read_text())[1]
    s = ctx.Session([binary, '--replay', str(case), '--ticks', ticks, '--trace', '--mute', '--no-title',
                     '--tier', 'plain'], 24, 80, ctx.env_for())
    s.finish()
    problems = []
    ctx.common_checks(s, 0, problems)
    if not re.search(rb'action 8 .*dash_hits [1-9]', s.err):
        problems.append('sprint hit replay never landed on a foe')
    return s, problems

ROWS.update({'sprint-live': sprint_live, 'sprint-lands': sprint_lands})


def level_look_after_c(binary, ctx):
    """A literal 0x63 goes through the live terminal, not a synthetic event.
    Compare its recorded run with headless output and inspect the bar's
    reserved edge; sample ECHO while the game owns the terminal."""
    import termios
    root = Path(ctx.ROOT) / 'target/pty/level-look'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    for tier in ('rich', 'plain'):
        for cols, rows in ((80, 24), (120, 40)):
            name = f'{tier}-{cols}x{rows}'
            save = root / (name + '.save')
            save.unlink(missing_ok=True)
            record = root / (name + '.pk')
            session = ctx.Session([binary, '--seed', '7', '--save', str(save),
                                   '--record', str(record), '--tier', tier,
                                   '--mute', '--no-title', '--no-truecolor', '--ticks', '24'],
                                  rows, cols, ctx.env_for())
            if termios.tcgetattr(session.master)[3] & termios.ECHO:
                problems.append(name + ': terminal echo is enabled during play')
            session.type(b'c', settle=.2)
            session.finish()
            ctx.common_checks(session, 0, problems)
            capture = root / (name + '.bin')
            capture.write_bytes(session.out)
            applied = subprocess.run([binary, '--apply', str(capture), '--size', f'{cols}x{rows}'],
                                     capture_output=True, check=True)
            text, sty, _ = applied.stdout.decode().split('--\n')
            dest = root / (name + '-headless')
            subprocess.run([binary, '--headless', '--script', str(record), '--frames', '24',
                            '--every', '24', '--tier', tier, '--dump', str(dest)], check=True)
            if text != (dest / 'final.txt').read_text() or sty != (dest / 'final.sty').read_text():
                problems.append(name + ': byte-c live/headless frame mismatch')
            if any(line[22].isalpha() for line in text.splitlines()[:5]):
                problems.append(name + ': lettering leaked into the stamina edge')
            if 'dodge' not in record.read_text():
                problems.append(name + ': literal c never recorded the action')
    session.evidence = 'byte 63, ECHO clear, 80x24/120x40 rich/plain, replay agreement and HUD edge'
    return session, problems


def level_look_recovery(binary, ctx):
    root = Path(ctx.ROOT) / 'target/pty/level-recovery'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    case = Path(ctx.ROOT) / 'tests/cases/scent-recover-80x24.pk'
    for tier in ('rich', 'plain'):
        session = ctx.Session([binary, '--replay', str(case), '--ticks', '120',
                               '--tier', tier, '--mute', '--no-title', '--no-truecolor'],
                              24, 80, ctx.env_for())
        session.finish()
        ctx.common_checks(session, 0, problems)
        capture = root / (tier + '.bin')
        capture.write_bytes(session.out)
        applied = subprocess.run([binary, '--apply', str(capture), '--size', '80x24'],
                                 capture_output=True, check=True)
        text, sty, _ = applied.stdout.decode().split('--\n')
        dest = root / tier
        subprocess.run([binary, '--headless', '--script', str(case), '--frames', '120',
                        '--every', '120', '--tier', tier, '--dump', str(dest)], check=True)
        if text != (dest / 'final.txt').read_text() or sty != (dest / 'final.sty').read_text():
            problems.append(tier + ': scent recovery live/headless mismatch')
        words = (dest / 'final.state').read_text().splitlines()[0].split()
        state = dict(zip(words[::2], map(int, words[1::2])))
        if state['mark'] != 0 or state['scent'] != 28:
            problems.append(tier + ': death scent was not recovered exactly')
    return session, problems


ROWS.update({'level-look-after-c': level_look_after_c,
             'level-look-recovery': level_look_recovery})

def den_contact(binary, ctx):
    """Walk from the den centre to its visible edge, enter, pause, leave.

    No snapshot, teleports or numeric fixture: these bytes also run on trunk.
    """
    import re
    root = Path(ctx.ROOT) / 'target/pty/den-contact'
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'journey.save'
    path.unlink(missing_ok=True)
    Path(str(path) + '.pending').unlink(missing_ok=True)
    s = ctx.Session([binary, '--seed', '7', '--save', str(path), '--tier', 'plain',
                     '--trace', '--mute', '--no-title'], 24, 80, ctx.env_for())
    s.type(b'?', settle=.15)
    s.type(b'\x1b[C', settle=.35)
    s.type(b'r', settle=.25)
    # A resting cub must ignore movement/combat, not queue a held arrow.
    s.type(b'\x1b[B ', settle=.25)
    s.type(b'\x1b', settle=.20)
    s.type(b'q')
    s.finish()
    problems = []
    ctx.common_checks(s, 0, problems)
    if b'Esc discard' not in s.out:
        problems.append('visible den edge: r never entered the rest scene')
    states = []
    for line in s.err.decode().splitlines():
        words = line.split()
        if words[:2] == ['trace', 'tick']:
            words = words[1:]
            states.append(dict(zip(words[::2], map(int, words[1::2]))))
    # New trace adds resting; the menu assertion above is baseline-compatible.
    rested = [v for v in states if v.get('resting') == 1]
    if rested and (len({(v['x'], v['y'], v['health'], v['action']) for v in rested}) != 1
                   or states[-1].get('resting') != 0):
        problems.append('rest did not pause, or Esc did not leave')
    return s, problems


def den_checkpoint(binary, ctx):
    """Live replay of the ordinary den8 -> den2 walk/rest/leave and fatal hit."""
    import re
    root = Path(ctx.ROOT)
    case = root / 'tests/cases/den-checkpoint.pk'
    ticks = re.search(r'# frames (\d+)', case.read_text())[1]
    session = ctx.Session([binary, '--replay', str(case), '--ticks', ticks,
                           '--tier', 'plain', '--trace', '--mute', '--no-title'],
                          24, 80, ctx.env_for())
    session.finish()
    problems = []
    ctx.common_checks(session, 0, problems)
    states = []
    for line in session.err.decode().splitlines():
        words = line.split()
        if words[:2] == ['trace', 'tick']:
            words = words[1:]
            states.append(dict(zip(words[::2], map(int, words[1::2]))))
    if not states:
        problems.append('checkpoint trace missing')
    else:
        final = states[-1]
        if not any(v.get('resting') == 1 and v['den_id'] == 2 for v in states):
            problems.append('did not rest at den2')
        if (final['area'], final['den_id'], final['x'], final['y'], final['deaths'], final['mark_area']) != (1, 2, -2688, 26240, 1, 1):
            problems.append('death failed to wake at den2 with its mark in the death area')
        if final['mark'] != 1 or final['health'] != 52:
            problems.append('death mark or rest healing missing')
    return session, problems


ROWS['den-contact'] = den_contact
ROWS['den-checkpoint'] = den_checkpoint


def rest_allocate(binary, ctx):
    """Actual arrow/Enter bytes: stage two stats, refuse, lower, confirm, discard."""
    root = Path(ctx.ROOT) / 'target/pty/cb04d-rest'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    for tier in ('rich', 'plain'):
        save = root / (tier + '.save')
        save.unlink(missing_ok=True)
        subprocess.run([binary, '--headless', '--script', str(Path(ctx.ROOT) / 'tests/cases/rest-menu-empty-80x24.pk'),
                        '--frames', '1', '--save', str(save), '--dump', str(root / ('setup-' + tier))], check=True, capture_output=True)
        session = ctx.Session([binary, '--save', str(save), '--tier', tier, '--trace', '--mute', '--no-title'], 24, 80, ctx.env_for())
        session.type(b'?', settle=.15)
        for key in (b'r', b'\x1b[C', b'\x1b[B', b'\x1b[C', b'\x1b[C', b'\x1b[D', b'\x1b[A', b'\x1b[A', b'\x1b[A', b'\r'):
            session.type(key, settle=.12)
        session.type(b'\x1b[C', settle=.12)  # pending heart at row zero; still affordable
        session.type(b'\x1b', settle=.2)
        session.type(b'q')
        session.finish()
        ctx.common_checks(session, 0, problems)
        states = trace_states(session)
        if not any(v.get('pending') == 2 and v.get('needed') == 75 for v in states):
            problems.append(tier + ': second stat/refused third purchase not witnessed')
        if b'Not enough scent' not in session.out:
            problems.append(tier + ': refusal not shown')
        if not any(v.get('level') == 2 and v.get('scent') == 25 for v in states):
            problems.append(tier + ': lower then confirm did not spend exactly 24')
        if not states or states[-1].get('resting') != 0 or states[-1].get('level') != 2 or states[-1].get('scent') != 25:
            problems.append(tier + ': Esc failed to discard next pending level')
        (root / (tier + '.trace')).write_bytes(session.err)
    return session, problems


def trace_states(session):
    states = []
    for line in session.err.decode().splitlines():
        words = line.split()
        if words[:2] == ['trace', 'tick']:
            words = words[1:]
            states.append(dict(zip(words[::2], map(int, words[1::2]))))
    return states


def doorway_edge(binary, ctx):
    """Resume at the meadow den, then inject north arrows along the shadow's east edge."""
    root = Path(ctx.ROOT) / 'target/pty/cb04d-door'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    for tier in ('rich', 'plain'):
        save = root / (tier + '.save')
        save.unlink(missing_ok=True)
        subprocess.run([binary, '--headless', '--script', str(Path(ctx.ROOT) / 'tests/cases/rest-larkmeadow-80x24.pk'),
                        '--frames', '1', '--save', str(save), '--dump', str(root / ('setup-' + tier))], check=True, capture_output=True)
        session = ctx.Session([binary, '--save', str(save), '--tier', tier, '--trace', '--mute', '--no-title'], 24, 80, ctx.env_for())
        session.type(b'\x1b[C', settle=.65)
        for _ in range(20):
            session.type(b'\x1b[A', settle=.06)
        session.type(b'q')
        session.finish()
        ctx.common_checks(session, 0, problems)
        states = trace_states(session)
        # North of the meadow lies the Stand since cb14 (area 7), not the thicket.
        changes = [(a, b) for a, b in zip(states, states[1:]) if a['area'] == 2 and b['area'] == 7]
        if not changes:
            problems.append(tier + ': northward edge approach did not leave meadow')
        elif not any(a['x'] >= 3 * 256 and a['y'] > 2 * 256 for a, _ in changes):
            problems.append(tier + ': crossing was not outside the old centre trigger')
        (root / (tier + '.trace')).write_bytes(session.err)
    return session, problems

ROWS.update({'rest-allocate': rest_allocate, 'doorway-edge': doorway_edge})


def doorway_return(binary, ctx):
    """Enter the shadow from its side, then immediately return without leaving its band."""
    root = Path(ctx.ROOT) / 'target/pty/cb04d-return'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    for tier in ('rich', 'plain'):
        save = root / (tier + '.save')
        save.unlink(missing_ok=True)
        subprocess.run([binary, '--headless', '--script', str(Path(ctx.ROOT) / 'tests/cases/rest-larkmeadow-80x24.pk'),
                        '--frames', '1', '--save', str(save), '--dump', str(root / ('setup-' + tier))], check=True, capture_output=True)
        session = ctx.Session([binary, '--save', str(save), '--tier', tier, '--trace', '--mute', '--no-title'], 24, 80, ctx.env_for())
        # Approach from the east: a horizontal body still overlaps the far-end
        # arrival shadow, and turning south makes it taller, never briefly clear.
        for _ in range(50):
            session.type(b'\x1b[C', settle=.06)
            if trace_states(session)[-1]['x'] >= 9 * 256:
                break
        for _ in range(50):
            session.type(b'\x1b[A', settle=.06)
            if trace_states(session)[-1]['y'] <= 2 * 256 + 128:
                break
        arrived = False
        for _ in range(60):
            session.type(b'\x1b[D', settle=.06)
            # The far-end arrival in the Stand (cb14: area 7 north of the meadow).
            if any(v['area'] == 7 for v in trace_states(session)):
                arrived = True
                break
        mark = len(trace_states(session))
        returned = False
        if arrived:
            for _ in range(40):
                session.type(b'\x1b[B', settle=.06)
                if any(v['area'] == 2 for v in trace_states(session)[mark:]):
                    returned = True
                    break
        session.type(b'q')
        session.finish()
        ctx.common_checks(session, 0, problems)
        if not arrived or not returned:
            problems.append(tier + ': arrival did not permit immediate reverse crossing')
        (root / (tier + '.trace')).write_bytes(session.err)
    return session, problems

ROWS['doorway-return'] = doorway_return


def den_world_memory(binary, ctx):
    """A killed Shingle encounter stays gone after a path and an open log return."""
    import re
    root = Path(ctx.ROOT)
    case = root / 'tests/cases/den-memory.pk'
    ticks = re.search(r'# frames (\d+)', case.read_text())[1]
    session = ctx.Session([binary, '--replay', str(case), '--ticks', ticks,
                           '--trace', '--mute', '--no-title', '--tier', 'plain'],
                          24, 80, ctx.env_for())
    # The case is longer since cb05 (the gate opens on Cinderwick and the log
    # mouth lies at the Shingle's other end: about 1,230 ticks, 21 s live).
    session.finish(timeout=60)
    problems = []
    ctx.common_checks(session, 0, problems)
    states = trace_states(session)
    # The gate opens on Cinderwick since cb05: a departure leaves the Shingle
    # for any area, a return comes back into it (the path from the town, the
    # log from Bramblehold).
    departure = next((a for a, b in zip(states, states[1:])
                      if a['area'] == 0 and b['area'] != 0), None)
    returns = [b for a, b in zip(states, states[1:]) if a['area'] != 0 and b['area'] == 0]
    if departure is None or departure['live_foes'] >= 9:
        problems.append('den-world-memory: witness never killed a Shingle foe')
    elif len(returns) != 2 or any(b['live_foes'] > departure['live_foes'] for b in returns):
        problems.append('den-world-memory: path/log return revived slain Shingle foes')
    if not states or any(v['deaths'] or v['resting'] for v in states):
        problems.append('den-world-memory: a death/rest invalidated the witness')
    (root / 'target/pty').mkdir(parents=True, exist_ok=True)
    (root / 'target/pty/den-world-memory.trace').write_bytes(session.err)
    return session, problems

ROWS['den-world-memory'] = den_world_memory
# cb06: the real opening, no injected scene age or shortened timer. Each
# skip is a real decoded arrow, recorded and compared with headless replay.
OPENING_SHOTS = [0, 210, 225, 300, 330, 360, 420, 480, 510, 600, 660, 720, 765, 789, 810, 840]


def _opening_skip_without_moving(session, timeout=2.0):
    """Observe the skip's input tick and one following tick, not a wall-clock guess."""
    import re
    import time
    pattern = rb'trace tick (\d+) .*? keys (\d+) .*? x (-?\d+) y (-?\d+) .*? scene (\d+)'
    before = re.findall(pattern, session.err)
    if not before or before[-1][4] != b'1':
        return False
    last_tick = int(before[-1][0])
    origin = before[-1][2:4]
    session.type(b'\x1b[C', settle=0)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session.pump(.02)
        after = [row for row in re.findall(pattern, session.err) if int(row[0]) > last_tick]
        if any(row[2:4] != origin for row in after):
            return False
        keyed = [row for row in after if int(row[1]) > 0]
        if keyed:
            if keyed[0][4] != b'0':
                return False
            # A second tick also catches a skip direction leaking into held movement.
            if int(after[-1][0]) > int(keyed[0][0]):
                return after[-1][4] == b'0'
    return False


def opening_live(binary, ctx, shot=None):
    import re
    import time
    label = 'complete' if shot is None else 'skip-%02d' % shot
    root = Path(ctx.ROOT) / 'target/pty' / ('opening-' + label)
    root.mkdir(parents=True, exist_ok=True)
    save = root / 'fresh.save'
    for suffix in ('', '.pending'):
        path = Path(str(save) + suffix)
        if path.exists():
            path.unlink()
    record = root / 'record.pk'
    env = ctx.env_for()
    env['HOME'] = str(root)
    session = ctx.Session([binary, '--seed', '1', '--save', str(save), '--record', str(record),
                           '--no-title', '--mute', '--trace', '--tier', 'plain',
                           '--no-truecolor', '--ticks', '920'], 24, 80, env)
    problems = []
    target = 902 if shot is None else max(12, OPENING_SHOTS[shot] + 3)
    deadline = time.monotonic() + 40
    tick = 0
    while tick < target and time.monotonic() < deadline:
        session.pump(.02)
        seen = re.findall(rb'trace tick (\d+)', session.err)
        if seen:
            tick = int(seen[-1])
    if tick < target:
        problems.append('opening did not reach tick %s' % target)
    if shot is not None:
        before = re.findall(rb'trace tick \d+ .*? x (-?\d+) y (-?\d+) .*? scene (\d+)', session.err)
        if not before or before[-1][2] != b'1':
            problems.append('skip was not in opening shot %d' % shot)
        if not _opening_skip_without_moving(session):
            problems.append('skip did not end scene without moving')
    elif not re.search(rb'trace tick 900 .*? area 0 .*? scene 0 ', session.err):
        problems.append('unskipped opening did not reach the Shingle at tick 900')
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    (root / 'opening.trace').write_bytes(session.err)
    text = record.read_text()
    if text.count('opening 1') != 1:
        problems.append('record must hold exactly one opening event')
    if 'opening 1' not in save.read_text():
        problems.append('seen flag did not persist')
    # Read the actual completed tick from the closing line, then reproduce
    # the terminal's last frame from the recording, not a parallel script.
    ended = re.search(rb'; (\d+) ticks,', session.err)
    if ended:
        dest = root / 'replay'
        subprocess.run([binary, '--headless', '--script', str(record), '--frames', ended[1].decode(),
                        '--every', ended[1].decode(), '--tier', 'plain', '--dump', str(dest)], check=True)
        capture = root / 'capture.bin'
        capture.write_bytes(session.out)
        applied = subprocess.run([binary, '--apply', str(capture), '--size', '80x24'], capture_output=True, check=True)
        text, sty, _ = applied.stdout.decode().split('--\n')
        if (dest / 'final.txt').read_text() != text:
            problems.append('recorded opening does not reproduce the final terminal frame')
        if (dest / 'final.sty').read_text() != sty:
            problems.append('recorded opening does not reproduce terminal styles')
    else:
        problems.append('no final tick count')
    if shot is None:
        samples = {'crossing': 120, 'crack': 210, 'freeze': 260, 'spread': 315,
                   'plate': 345, 'fall': 390, 'underwater': 440, 'black': 495,
                   'blink1-open': 555, 'blink1-close': 630, 'blink1-peak': 600,
                   'blink1-shut': 660, 'blink2-open': 690, 'blink2-close': 744,
                   'blink2-shut': 765, 'blink3-open': 777, 'blink3-close': 800,
                   'blink3-shut': 810, 'clear-open': 825, 'clear': 870}
        for tier in ('plain', 'rich'):
            for name, age in samples.items():
                dest = root / ('recorded-' + name + '-' + tier)
                subprocess.run([binary, '--headless', '--script', str(record),
                                '--frames', str(age), '--every', str(age),
                                '--tier', tier, '--dump', str(dest)], check=True)
                golden = Path(ctx.ROOT) / ('tests/goldens/opening-%s-80x24-%s' % (name, tier))
                for extension in ('txt', 'sty'):
                    if (dest / ('final.' + extension)).read_bytes() != (golden / ('final.' + extension)).read_bytes():
                        problems.append('recorded shot %s/%s differs from %s golden' % (name, tier, extension))
    return session, problems


ROWS['opening-complete'] = opening_live
for _shot in range(len(OPENING_SHOTS)):
    ROWS['opening-skip-%02d' % _shot] = lambda binary, ctx, shot=_shot: opening_live(binary, ctx, shot)


def _opening_evidence_readable(home):
    """Publish only this synthetic fixture's evidence to the artifact reader.

    mkdtemp uses0700. Docker creates it as root, while the host uploader
    runs as another uid; rootless podman hides that ownership mismatch.
    Keep failure traces rather than deleting them, including partial output.
    """
    home.chmod(0o755)
    for directory, dirs, files in os.walk(home):
        for name in dirs:
            path = Path(directory) / name
            if not path.is_symlink():
                path.chmod(0o755)  # before os.walk descends into this child
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                path.chmod(0o644)


def opening_quit_due(binary, ctx):
    """A quit on the commit tick must not cancel an already-due seen flag.

    Keep opening-skip-01 unchanged. This drives its losing interleaving
    deliberately, then relaunches from the actual file, not a fixture.
    """
    import re
    import tempfile
    import time
    root = Path(ctx.ROOT) / 'target/pty/opening-quit-due'
    root.mkdir(parents=True, exist_ok=True)
    problems = []
    adjacent = 0
    for explicit in (False, True):
        for attempt in range(2):
            home = Path(tempfile.mkdtemp(prefix='fresh-', dir=root))
            try:
                env = ctx.env_for()
                env['HOME'] = str(home)
                path = home / ('missing/explicit.save' if explicit else '.cub/save')
                record = home / 'record.pk'
                args = [binary, '--seed', '1', '--no-title', '--mute', '--trace', '--tier', 'plain']
                if explicit:
                    args += ['--save', str(path)]
                session = ctx.Session(args + ['--record', str(record)], 24, 80, env)
                session.type(b'\x1b[C', settle=0)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    session.pump(.001)
                    if re.search(rb'trace tick \d+ .*? scene 0 ', session.err):
                        break
                else:
                    problems.append('opening never acknowledged the skip')
                session.type(b'q', settle=0)
                session.finish()
                ctx.common_checks(session, 0, problems)
                (home / 'first.trace').write_bytes(session.err)
                text = record.read_text()
                skipped = re.search(r'^t (\d+) right$', text, re.M)
                quit_at = re.search(r'^t (\d+) quit$', text, re.M)
                if skipped and quit_at and int(quit_at[1]) == int(skipped[1]) + 1:
                    adjacent += 1
                if 'opening 1' not in path.read_text():
                    problems.append('due seen flag lost on quit (%s attempt%d)' % ('explicit' if explicit else 'default', attempt))
                if Path(str(path) + '.pending').exists():
                    problems.append('owned stage survived quit')
                resumed = ctx.Session(args + ['--ticks', '2'], 24, 80, env)
                resumed.finish()
                ctx.common_checks(resumed, 0, problems)
                (home / 'resumed.trace').write_bytes(resumed.err)
                if re.search(rb'trace tick \d+ .*? scene 1 ', resumed.err):
                    problems.append('relaunch replayed an opening already seen')
            finally:
                _opening_evidence_readable(home)
    if adjacent == 0:
        problems.append('no adjacent skip/quit interleaving witnessed')
    resumed.evidence = '%d adjacent skip/quit pairs; fresh HOME and explicit path; relaunch checked' % adjacent
    return resumed, problems


ROWS['opening-quit-due'] = opening_quit_due




def _agree(binary, ctx, case_name, ticks, check, tier="plain", timeout=30):
    """cb05: a real-key witness replayed through the pty, its capture applied
    and compared with the headless frame, and its trace checked for the event
    the row names (a town passage, an Ashen parried, an ember touched, a
    yard's cache dug)."""
    root = Path(ctx.ROOT)
    case = root / 'tests' / 'cases' / (case_name + '.pk')
    s = ctx.Session([binary, '--replay', str(case), '--ticks', str(ticks), '--tier', tier, '--no-truecolor', '--mute'], 24, 80, ctx.env_for())
    s.finish(timeout=timeout)
    problems = []
    ctx.common_checks(s, 0, problems)
    dest = root / 'target' / 'pty' / (case_name if tier == 'plain' else case_name + '-' + tier)
    dest.mkdir(parents=True, exist_ok=True)
    cap = dest / 'capture.bin'
    cap.write_bytes(s.out)
    applied = subprocess.run([binary, '--apply', str(cap), '--size', '80x24'], capture_output=True, check=True)
    traced = subprocess.run([binary, '--headless', '--script', str(case), '--frames', str(ticks), '--every', str(ticks), '--tier', tier, '--trace', '--dump', str(dest)], capture_output=True, text=True, check=True)
    text, sty, _ = applied.stdout.decode().split('--\n')
    if text != (dest / 'final.txt').read_text() or sty != (dest / 'final.sty').read_text():
        problems.append(case_name + ': the live frame differs from the headless frame')
    states, foes, tick = {}, {}, None
    for line in traced.stderr.splitlines():
        words = line.split()
        if words[:1] == ['tick']:
            st = dict(zip(words[::2], map(int, words[1::2])))
            tick = st['tick']
            states[tick] = st
            foes[tick] = []
        elif words[:1] == ['foe']:
            foes[tick].append(dict(zip(words[::2], map(int, words[1::2]))))
    problem = check(states, foes)
    if problem:
        problems.append(problem)
    return s, problems


def _ticks_of(ctx, case_name):
    import re
    text = (Path(ctx.ROOT) / 'tests' / 'cases' / (case_name + '.pk')).read_text()
    return int(re.search(r'# frames (\d+)', text)[1])


def town_passage(binary, ctx):
    def check(states, foes):
        if not any(v['area'] == 6 for v in states.values()):
            return 'the passage row never stood in Cinderwick'
        return None
    return _agree(binary, ctx, 'town-passage', _ticks_of(ctx, 'town-passage'), check)


def ashen_parry(binary, ctx):
    def check(states, foes):
        wound = [t for t, fs in foes.items() if any(f['kind'] == 8 and f['phase'] == 1 for f in fs)]
        staggered = [t for t, fs in foes.items() if any(f['kind'] == 8 and f['phase'] == 4 for f in fs)]
        if not wound or not staggered or min(staggered) <= min(wound):
            return 'no Ashen wound up and was staggered'
        return None
    return _agree(binary, ctx, 'ashen-parry', _ticks_of(ctx, 'ashen-parry'), check)


def ember_touch(binary, ctx):
    def check(states, foes):
        healths = [v['health'] for t, v in sorted(states.items())]
        if not healths or min(healths) >= healths[0]:
            return 'the ember did not burn'
        return None
    return _agree(binary, ctx, 'ember-touch', _ticks_of(ctx, 'ember-touch'), check)


def yard_cache(binary, ctx):
    def check(states, foes):
        final = states[max(states)]
        if not final['caches'] & (1 << 8):
            return "the yard's cache was not dug"
        if not any(f['kind'] == 8 and f['health'] <= 0 for f in foes[max(foes)]):
            return 'the guard was not fought down'
        return None
    return _agree(binary, ctx, 'yard-cache', _ticks_of(ctx, 'yard-cache'), check)


ROWS.update({'town-passage': town_passage, 'ashen-parry': ashen_parry,
             'ember-touch': ember_touch, 'yard-cache': yard_cache})


def cb04b_traces(session):
    import re
    rows = []
    for line in session.err.decode(errors='replace').splitlines():
        if line.startswith('trace tick '):
            rows.append({k: int(v) for k, v in re.findall(r'(\w+) (-?\d+)', line)})
    return rows


def cb04b_event(key, kind=1, mods=1):
    if key in 'ABCD':
        return f'\x1b[1;{mods}:{kind}{key}'.encode()
    return f'\x1b[{ord(key)};{mods}:{kind}u'.encode()


def cb04b_session(binary, ctx, name, tier, pace=100, ticks=0):
    dest = Path(ctx.ROOT) / 'target' / 'pty' / ('cb04b-' + name + '-' + tier)
    dest.mkdir(parents=True, exist_ok=True)
    save = dest / 'save'
    if save.exists():
        save.unlink()
    env = ctx.env_for()
    env['HOME'] = str(dest)
    s = ctx.Session([binary, '--seed', '1', '--tier', tier, '--trace', '--mute',
                     '--no-title', '--combat-witness', '--save', str(save),
                     '--record', str(dest / 'record.pk'), '--pace', str(pace),
                     '--ticks', str(ticks), '--no-truecolor'], 40, 120, env,
                    replies=[(b'\x1b[?u', b'\x1b[?0u')])
    import time
    until = time.monotonic() + 3
    while not cb04b_traces(s) and time.monotonic() < until:
        s.pump(.01)
    return s, dest


def cb04b_direction_row(aim, arrows, action, hold=0):
    def row(binary, ctx):
        problems = []
        for tier in ('rich', 'plain'):
            s, dest = cb04b_session(binary, ctx, f'{action}-{aim}-{hold}', tier)
            if hold:
                s.type(b''.join(cb04b_event(k) for k in arrows), settle=hold / 30 + .05)
                before = cb04b_traces(s)[-1]
                s.type(cb04b_event(action), settle=.62)
            else:
                before = cb04b_traces(s)[-1]
                s.type(b''.join(cb04b_event(k) for k in arrows) + cb04b_event(action), settle=.62)
            s.type(cb04b_event('q'))
            s.finish()
            ctx.common_checks(s, 0, problems)
            rows = cb04b_traces(s)
            active = [r for r in rows if r.get('action') == (4 if action == 'c' else 1)
                      and r['tick'] > before['tick']]
            if not active or any(r['aim'] != aim for r in active):
                problems.append(f'{tier}: held aim {aim} did not latch')
            if not any(r.get('exact') == 1 for r in rows):
                problems.append(f'{tier}: no negotiated exact state')
            if b'\x1b[>11u' not in s.out or b'\x1b[<u' not in s.out:
                problems.append(f'{tier}: missing keyboard push/pop')
            if active and action == 'c':
                last = active[-1]
                held_ticks = 0
                if hold:
                    first_held = next((r['tick'] for r in rows if r.get('held') == aim), active[0]['tick'])
                    held_ticks = active[0]['tick'] - first_held
                    if held_ticks < hold:
                        problems.append(f'{tier}: chord held only {held_ticks} ticks, wanted at least {hold}')
                dx, dy = last['x'] - before['x'], last['y'] - before['y']
                print(f'cb04b roll tier={tier} aim={aim} hold_min={hold} held_ticks={held_ticks} dx={dx} dy={dy} heading={last["heading"]} blocked={last["blocked"]}')
                if last['heading'] != aim:
                    problems.append(f'{tier}: roll did not keep facing {aim}')
                if not hold and aim in (0, 64, 128, 192):
                    expected = {0: (0, -2560), 64: (2560, 0), 128: (0, 2560), 192: (-2560, 0)}[aim]
                    if (dx, dy) != expected:
                        problems.append(f'{tier}: clear cardinal distance {(dx, dy)} != {expected}')
            (dest / 'trace.txt').write_bytes(s.err)
        return s, problems
    return row


def cb04b_held_resume(binary, ctx):
    problems = []
    for tier in ('rich', 'plain'):
        s, dest = cb04b_session(binary, ctx, 'resume', tier)
        s.type(cb04b_event('B'), settle=.12)
        s.type(cb04b_event('D'), settle=.12)
        s.type(cb04b_event('D', 3), settle=.18)
        rows = cb04b_traces(s)
        if rows[-1].get('held') != 128:
            problems.append(f'{tier}: releasing Left lost still-held Down')
        s.type(cb04b_event('B', 3) + cb04b_event('C', mods=5), settle=.15)
        if cb04b_traces(s)[-1].get('sprint') != 1:
            problems.append(f'{tier}: Ctrl+Right did not sprint')
        # Modifier mask on a physical Control release, Right stays held.
        s.type(b'\x1b[57442;1:3u', settle=.15)
        last = cb04b_traces(s)[-1]
        if last.get('sprint') != 0 or last.get('held') != 64:
            problems.append(f'{tier}: Control release stopped the arrow or kept sprinting')
        s.type(cb04b_event('q'))
        s.finish()
        ctx.common_checks(s, 0, problems)
        (dest / 'trace.txt').write_bytes(s.err)
    return s, problems


ROWS['cb04b-held-resume'] = cb04b_held_resume
for _aim, _arrows in [(0, 'A'), (32, 'AC'), (64, 'C'), (96, 'BC'),
                     (128, 'B'), (160, 'BD'), (192, 'D'), (224, 'AD')]:
    ROWS[f'cb04b-roll-{_aim}'] = cb04b_direction_row(_aim, _arrows, 'c')
    ROWS[f'cb04b-bite-{_aim}'] = cb04b_direction_row(_aim, _arrows, ' ')
ROWS['cb04b-roll-none'] = cb04b_direction_row(0, '', 'c')
ROWS['cb04b-roll-held30-right'] = cb04b_direction_row(64, 'C', 'c', 30)
ROWS['cb04b-roll-held30-diagonal'] = cb04b_direction_row(224, 'AD', 'c', 30)


def cb04b_pace_replay(binary, ctx):
    problems = []
    for tier in ('rich', 'plain'):
        s, dest = cb04b_session(binary, ctx, 'pace-replay', tier, pace=150, ticks=24)
        s.type(cb04b_event('C'), settle=.1)
        s.finish()
        ctx.common_checks(s, 0, problems)
        trace = cb04b_traces(s)
        if not trace or max(r['speed'] for r in trace) != 120:
            problems.append(tier + ': --pace150 did not reach120 FP/tick')
        record = dest / 'record.pk'
        if 't 0 pace 150' not in record.read_text() or 'exact' not in record.read_text():
            problems.append(tier + ': pace/exact mode missing from recording')
        capture = dest / 'capture.bin'
        capture.write_bytes(s.out)
        applied = subprocess.run([binary, '--apply', str(capture), '--size', '120x40'],
                                 capture_output=True, check=True)
        text, sty, _ = applied.stdout.decode().split('--\n')
        replayed = dest / 'replayed'
        subprocess.run([binary, '--headless', '--script', str(record), '--frames', '24',
                        '--every', '24', '--tier', tier, '--dump', str(replayed)], check=True)
        if text != (replayed / 'final.txt').read_text() or sty != (replayed / 'final.sty').read_text():
            problems.append(tier + ': exact input/pace replay differs from live frame')
    return s, problems


ROWS['cb04b-pace-replay'] = cb04b_pace_replay


def cb04b_enhanced_control_c(binary, ctx):
    """CSI-u Ctrl+C exits; its release does not. No signals are sent by the harness."""
    problems = []
    for tier in ('rich', 'plain'):
        session, dest = cb04b_session(binary, ctx, 'control-c', tier, ticks=90)
        session.type(cb04b_event('c', kind=3, mods=5), settle=.15)
        if session.eof:
            problems.append(tier + ': Control-C release interrupted the game')
        else:
            session.type(cb04b_event('c', mods=5), settle=.15)
        # The tick limit also bounds the deliberately broken implementation;
        # no q fallback may disguise a failure to interpret Control-C.
        session.finish(timeout=6)
        ctx.common_checks(session, 0, problems)
        if b'ended by Ctrl-C' not in session.err:
            problems.append(tier + ': enhanced Control-C did not end the session')
        record = (dest / 'record.pk').read_text().splitlines()
        if sum(line.endswith(' interrupt') for line in record) != 1:
            problems.append(tier + ': Control-C press was not recorded once as interrupt')
        if any(line.endswith(' dodge') for line in record):
            problems.append(tier + ': enhanced Control-C was recorded as a roll')
        if session.out.count(b'\x1b[>11u') != 1 or session.out.count(b'\x1b[<u') != 1:
            problems.append(tier + ': keyboard stack was not pushed and popped exactly once')
        if session.out.rfind(b'\x1b[<u') > session.out.rfind(b'\x1b[?1049l'):
            problems.append(tier + ': keyboard pop followed alternate-screen exit')
        (dest / 'trace.txt').write_bytes(session.err)
        (dest / 'capture.bin').write_bytes(session.out)
    return session, problems


ROWS['cb04b-enhanced-control-c'] = cb04b_enhanced_control_c


def predecessor_save_row(name):
    """Resume actual predecessor output, unlike the isolated fresh-journey rows."""
    def row(binary, ctx):
        import re
        import shutil
        fixture = Path(ctx.ROOT) / 'tests/saves' / (name + '.save')
        original = fixture.read_bytes()
        words = original.decode().split()
        expected_seed = int(words[words.index('seed') + 1])
        expected_played = int(words[words.index('played') + 1])
        masks = list(map(int, original.decode().split('slain ', 1)[1].splitlines()[0].split()))
        root = Path(ctx.ROOT) / 'target/pty/predecessor-save'
        root.mkdir(parents=True, exist_ok=True)
        save = fresh_save(root)
        shutil.copyfile(fixture, save)
        record = save.parent / 'resumed.pk'
        env = ctx.env_for()
        env['HOME'] = str(save.parent)
        session = ctx.Session([binary, '--save', str(save), '--record', str(record),
                               '--ticks', '15', '--trace', '--mute', '--no-title', '--tier', 'plain'],
                              24, 80, env)
        session.finish()
        problems = []
        ctx.common_checks(session, 0, problems)
        recorded = record.read_text() if record.exists() else ''
        saved = {int(k): int(v) for k, v in re.findall(r'^t 0 saved-(\d+) (-?\d+)$', recorded, re.M)}
        if (saved.get(0), saved.get(27), saved.get(23)) != (expected_seed, expected_played, 1):
            problems.append(name + ': did not resume the writer seed, played ticks and seen opening')
        if len(masks) != 7 or [saved.get(30 + i) for i in range(7)] != masks:
            problems.append(name + ': did not preserve all seven area masks')
        states = trace_states(session)
        if not states or any(state['scene'] != 0 for state in states):
            problems.append(name + ': resumed journey repeated the opening')
        if fixture.read_bytes() != original:
            problems.append(name + ': changed the committed writer fixture')
        session.evidence = name + ', actual predecessor-written seven-area save'
        return session, problems
    return row


ROWS['trunk-save-resume'] = predecessor_save_row('trunk-95a4889d')
ROWS['cb05-save-resume'] = predecessor_save_row('cb05-4a7cd345')
def cb07_fur_centroid(text, sty, rows, cols, rich):
    """The centroid of the cub's drawn pixels in a dumped frame: cells in the fur
    colour (180 rich, bold 11 plain) within the frame's middle, decoded to pixels
    (two across and four down a cell; braille and block cells on the rich tier,
    a cell a pixel on the plain), as combatproof.lit does in the game."""
    lines = text.split('\n')
    sx = sy = n = 0
    for r, sl in enumerate(sty.split('\n')):
        if not sl or r not in rows:
            continue
        c = 0
        for run in sl.split():
            spec, count = run.split('*')
            fg = int(spec.split(',')[0])
            count = int(count)
            if fg in ((180, 137) if rich else (11, 3)):
                for cc in range(c, c + count):
                    if cc not in cols or cc >= len(lines[r]):
                        continue
                    cp = ord(lines[r][cc])
                    if cp == 32 or chr(cp) in '*:]~':
                        continue
                    if not rich:
                        sx += cc * 2
                        sy += r * 4
                        n += 1
                        continue
                    bits = {0x2588: 255, 0x2580: 27, 0x2584: 228, 0x258C: 71, 0x2590: 184}.get(cp)
                    if bits is None:
                        bits = cp - 0x2800 if 0x2800 <= cp < 0x2900 else 255
                    for bit in (1, 2, 4, 8, 16, 32, 64, 128):
                        if bits & bit:
                            sx += cc * 2 + (1 if bit in (8, 16, 32, 128) else 0)
                            sy += r * 4 + {1: 0, 8: 0, 2: 1, 16: 1, 4: 2, 32: 2, 64: 3, 128: 3}[bit]
                            n += 1
            c += count
    return (sx / n, sy / n, n) if n else (0, 0, 0)


def cb07_strikes(binary, ctx):
    """Three Space presses through the real input loop (cb07): the recorded
    journey is replayed headless a frame a tick, and the frames must show the
    three strikes as the strike census does: the first hit's body a cell forward
    and a cell to the aim's left for four ticks, the second's a cell forward and
    right, the third's two cells forward with the head out on both swings."""
    import re
    problems = []
    for tier in ('rich', 'plain'):
        s, dest = cb04b_session(binary, ctx, 'strikes', tier)
        s.type(cb04b_event('C'), settle=.12)
        s.type(cb04b_event('C', 3), settle=.30)
        s.type(cb04b_event(' '), settle=.25)
        s.type(cb04b_event(' '), settle=.37)
        s.type(cb04b_event(' '), settle=1.2)
        s.type(cb04b_event('q'))
        s.finish()
        ctx.common_checks(s, 0, problems)
        (dest / 'trace.txt').write_bytes(s.err)
        live = cb04b_traces(s)
        for combo in (1, 2, 3):
            if not any(r.get('action') == 1 and r.get('combo') == combo and r.get('aim') == 64 for r in live):
                problems.append(f'{tier}: live combo {combo} aimed east never committed')
        record = dest / 'record.pk'
        if not record.exists():
            problems.append(f'{tier}: no recording')
            continue
        ticks = max(r['tick'] for r in live)
        frames = dest / 'frames'
        p = subprocess.run([binary, '--headless', '--script', str(record), '--frames', str(ticks),
                            '--every', '1', '--tier', tier, '--trace', '--size', '120x40', '--dump', str(frames)],
                           capture_output=True, text=True)
        if p.returncode != 0:
            problems.append(f'{tier}: headless replay of the recording failed: {p.stderr[-200:]}')
            continue
        states = {}
        for line in p.stderr.splitlines():
            words = line.split()
            if words[:1] == ['tick']:
                st = dict(zip(words[::2], map(int, words[1::2])))
                states[st['tick']] = st
        rich = tier == 'rich'
        rows = range(20 - 6, 20 + 7)
        cols = range(60 - 9, 60 + 10)
        centroids = {}
        for tick, st in states.items():
            f = frames / f'frame-{tick:04d}'
            if not (f.with_suffix('.txt')).exists():
                continue
            centroids[tick] = cb07_fur_centroid(f.with_suffix('.txt').read_text(), f.with_suffix('.sty').read_text(), rows, cols, rich)
        # Each bite: the standing centroid is the last frame of the previous
        # action (the cub idle, or the previous recovery's last tick, both
        # at the commitment point). Aim east: forward is +x, left is -y.
        bites = {}
        for tick in sorted(states):
            st = states[tick]
            if st.get('action') == 1 and st.get('combo') in (1, 2, 3):
                bites.setdefault(st['combo'], []).append(tick)
        for combo, bite_ticks in sorted(bites.items()):
            start = bite_ticks[0]
            before = centroids.get(start - 1)
            if not before or before[2] == 0:
                problems.append(f'{tier}: no standing frame before hit {combo}')
                continue
            peaks = []
            for age, tick in enumerate(bite_ticks):
                c = centroids.get(tick)
                if not c or c[2] == 0:
                    continue
                forward = (c[0] - before[0]) / 2
                left = -(c[1] - before[1]) / 4
                peaks.append((age, round(forward, 2), round(left, 2), c[2]))
            print(f'cb07 strikes tier={tier} hit={combo} ' + ' '.join(f'{a}:{f}/{l}' for a, f, l, _ in peaks))
            # The strike census holds the whole cells exactly on the drawing
            # alone; a recorded frame also carries the marks drawn over the
            # body (the landing star, the posture marks), which this row
            # leaves out of the centroid at a few hundredths' cost.
            held = [(a, f, l) for a, f, l, _ in peaks if 3 <= a <= (8 if combo == 3 else 6)]
            if combo == 1 and not (len(held) >= 4 and all(f >= .9 and l >= .9 for _, f, l in held)):
                problems.append(f'{tier}: hit 1 is not a cell forward-left for four ticks: {held}')
            if combo == 2 and not (len(held) >= 4 and all(f >= .9 and l <= -.9 for _, f, l in held)):
                problems.append(f'{tier}: hit 2 is not a cell forward-right for four ticks: {held}')
            if combo == 3 and not (len(held) >= 6 and all(f >= 1.9 for _, f, _l in held)):
                problems.append(f'{tier}: hit 3 is not two cells forward for six ticks: {held}')
            if combo == 3:
                swings = [(a, l) for a, f, l, _ in peaks if 5 <= a <= 12]
                lefts = [l for a, l in swings if (a - 5) // 2 % 2 == 0]
                rights = [l for a, l in swings if (a - 5) // 2 % 2 == 1]
                if not (len(lefts) == 4 and len(rights) == 4 and min(lefts) > max(rights)):
                    problems.append(f'{tier}: hit 3 head does not swing left then right twice: {swings}')
            last = bite_ticks[-1]
            c = centroids.get(last)
            if c and c[2] and (abs(c[0] - before[0]) > 1 or abs(c[1] - before[1]) > 2):
                problems.append(f'{tier}: hit {combo} did not ease back to the commitment point')
    return s, problems


ROWS['cb07-strikes'] = cb07_strikes




def cb08_diagonal_live(binary, ctx):
    """Actual decoded up+left, movement and bite, at both fields and tiers."""
    import re
    root = Path(ctx.ROOT) / 'target/pty/cb08-diagonals'
    root.mkdir(parents=True, exist_ok=True)
    env = ctx.env_for()
    env['HOME'] = str(root)
    problems = []
    for tier in ('rich', 'plain'):
        for cols, rows in ((80, 24), (200, 60)):
            for mode in ('walk', 'bite'):
                name = f'{tier}-{cols}-{mode}'
                record = root / (name + '.pk')
                # Every row owns a fresh journey, not an earlier build's
                # default save under the shared test HOME.
                save = root / (name + '.save')
                save.unlink(missing_ok=True)
                Path(str(save) + '.pending').unlink(missing_ok=True)
                session = ctx.Session([binary, '--seed', '7', '--save', str(save), '--tier', tier,
                                       '--trace', '--mute', '--no-title',
                                       '--record', str(record)], rows, cols, env)
                session.type(b'?', settle=.15)
                session.type(b'\x1b[A\x1b[D' + (b' ' if mode == 'bite' else b''), settle=.4)
                session.type(b'q')
                session.finish()
                ctx.common_checks(session, 0, problems)
                (root / (name + '.trace')).write_bytes(session.err)
                cap = root / (name + '.capture')
                cap.write_bytes(session.out)
                applied = subprocess.run([binary, '--apply', str(cap), '--size', f'{cols}x{rows}'],
                                         capture_output=True, check=True)
                (root / (name + '.frame')).write_bytes(applied.stdout)
                action = b'action 1 aim 224' if mode == 'bite' else b'action 0'
                if not any(action in line and b'body 7 ' in line for line in session.err.splitlines()):
                    problems.append(name + ': real input did not draw the north-west body')
                if mode == 'walk' and not re.search(rb'heading 224 target 224 speed [1-9]', session.err):
                    problems.append(name + ': diagonal body never moved')
    return session, problems


ROWS['cb08-diagonal-live'] = cb08_diagonal_live


def cb08_whisper_flank(binary, ctx):
    """A real-key flank bite lands while the old centre cone misses."""
    import math

    def check(states, foes):
        for tick, state in states.items():
            if tick - 1 not in foes or state['action'] != 1:
                continue
            before = {f['foe']: f for f in foes[tick - 1]}
            for foe in foes[tick]:
                old = before.get(foe['foe'])
                if foe['kind'] != 5 or old is None or foe['health'] >= old['health']:
                    continue
                # The former centre-to-centre predicate, using the target
                # before its AI step and the actual committed slanted cone.
                angle = state['cone'] * math.tau / 256
                sine, cosine = round(256 * math.sin(angle)), round(256 * math.cos(angle))
                committed = states.get(state['started'])
                if committed is None:
                    continue
                misses = []
                for origin in (state, committed):
                    dx, dy = old['x'] - origin['x'], old['y'] - origin['y']
                    dot, cross = dx * sine - dy * cosine, dx * cosine + dy * sine
                    misses.append(dot < 0 or abs(cross) > dot)
                # cb07 already swept both endpoints with centre cones:
                # the witness must need BODY intersection at both, not
                # merely reproduce its commitment-point correction.
                if all(misses) and foe['last_hit'] == state['started']:
                    return None
        return 'Whisper never took a bite outside the former centre cone'

    problems = []
    for tier in ('rich', 'plain'):
        session, found = _agree(binary, ctx, 'whisper-flank',
                                _ticks_of(ctx, 'whisper-flank'), check,
                                tier=tier, timeout=50)
        problems.extend(found)
    return session, problems


ROWS['cb08-whisper-flank'] = cb08_whisper_flank


def cb10_ghostty_repeat(binary, ctx):
    """macOS Ghostty protocol fixture: injected kitty bytes, not a physical capture."""
    problems = []
    for tier in ('rich', 'plain'):
        for delay, rate in ((.250, .030), (.500, .060)):
            name = f'cb10-ghostty-{int(delay * 1000)}-{int(rate * 1000)}'
            s, dest = cb04b_session(binary, ctx, name, tier)
            # Ghostty answers the support query; cub requests flags11.
            # Left Control down, Right press, then event-type2 repeats.
            s.type(b'\x1b[57442;5u\x1b[1;5:1C', settle=delay)
            for _ in range(10):
                s.type(b'\x1b[1;5:2C', settle=rate)
            held = cb04b_traces(s)
            first = next((i for i, row in enumerate(held) if row.get('sprint') == 1), None)
            if first is None or any(row.get('sprint') != 1 or row.get('exact') != 1
                                    or row.get('held') != 64 for row in held[first:]):
                problems.append(f'{name} {tier}: enhanced moving sprint dropped across repeats')
            if b'\x1b[>11u' not in s.out:
                problems.append(f'{name} {tier}: flags11 not requested')
            s.type(b'\x1b[57442;1:3u', settle=.08)
            last = cb04b_traces(s)[-1]
            if last.get('sprint') != 0 or last.get('held') != 64:
                problems.append(f'{name} {tier}: Control release not immediate or lost Right')
            s.type(b'\x1b[1;1:3C', settle=.08)
            if cb04b_traces(s)[-1].get('held') != -1:
                problems.append(f'{name} {tier}: Right release stayed held')
            s.type(cb04b_event('q'))
            s.finish()
            ctx.common_checks(s, 0, problems)
            (dest / 'trace.txt').write_bytes(s.err)
            print(f'cb10 macOS Ghostty injected kitty row tier={tier} delay={delay} rate={rate} flags=11')
    return s, problems


ROWS['cb10-ghostty-repeat'] = cb10_ghostty_repeat


def cb12_death_card(binary, ctx):
    problems = []
    for tier in ('rich', 'plain'):
        for name in ('cb12-fallen-word', 'cb12-fallen-half', 'cb12-fallen-closed'):
            def check(states, foes):
                last = states[max(states)]
                if last['action'] != 6 or last['mark_scent'] != 300 or last['deaths'] != 1:
                    return 'death scene moved the mark or woke early'
                return None
            session, found = _agree(binary, ctx, name, _ticks_of(ctx, name), check, tier=tier)
            problems.extend(found)
    return session, problems


def cb12_counter_frames(binary, ctx):
    import re
    import json
    problems, measurements = [], []
    case = Path(ctx.ROOT) / 'tests/cases/cb12-scent-burst.pk'
    for tier in ('rich', 'plain'):
        for cols, rows in ((80, 24), (200, 60)):
            dest = Path(ctx.ROOT) / 'target/pty' / ('cb12-counter-' + tier + '-' + str(cols))
            dest.mkdir(parents=True, exist_ok=True)
            sized_case = dest / 'burst.pk'
            sized_case.write_text(case.read_text().replace('size 80x24', 'size ' + str(cols) + 'x' + str(rows)))
            session = ctx.Session([binary, '--replay', str(sized_case), '--ticks', '20', '--tier', tier,
                                   '--size', str(cols) + 'x' + str(rows), '--mute', '--trace'], rows, cols, ctx.env_for())
            session.finish(timeout=30)
            ctx.common_checks(session, 0, problems)
            flushed = [(int(t), int(v), int(us)) for t, v, us in re.findall(
                rb'trace counter tick (\d+) value (\d+) flush_us (\d+)', session.err)]
            if [v for _, v, _ in flushed] != list(range(1, 1001)):
                problems.append('counter did not flush every integer on ' + tier + ' ' + str(cols))
            batches = [(int(t), int(n), int(us)) for t, n, us in re.findall(
                rb'trace counter-batch tick (\d+) frames (\d+) wall_us (\d+)', session.err)]
            costs = {t: us for t, n, us in batches}
            if set(costs) != set(range(1, 21)) or any(n != 50 for _, n, _ in batches):
                problems.append('counter did not finish on simulation tick twenty')
            maximum = max(costs.values(), default=0)
            if maximum > 33333:
                problems.append('partial counter repaint exceeded the tick budget')
            ended = re.search(rb'; (\d+) ticks, .*? (\d+) dropped,', session.err)
            if not ended or tuple(map(int, ended.groups())) != (20, 0):
                problems.append('counter caused late/catch-up frames instead of twenty ordinary ticks')
            measurements.append({'tier': tier, 'size': [cols, rows], 'frames': len(flushed),
                                 'max_batch_wall_us': maximum,
                                 'over_33333_us': sum(v > 33333 for v in costs.values()),
                                 'ticks': int(ended[1]) if ended else -1,
                                 'dropped': int(ended[2]) if ended else -1})
            cap = dest / 'capture.bin'
            cap.write_bytes(session.out)
            applied = subprocess.run([binary, '--apply', str(cap), '--size', str(cols) + 'x' + str(rows)],
                                     check=True, capture_output=True, text=True)
            subprocess.run([binary, '--headless', '--replay', str(sized_case), '--frames', '20', '--every', '20',
                            '--tier', tier, '--dump', str(dest)], check=True, capture_output=True)
            text, style, _ = applied.stdout.split('--\n')
            if text != (dest / 'final.txt').read_text() or style != (dest / 'final.sty').read_text():
                problems.append('final full frame diverged after partial counter repaint')
    dest = Path(ctx.ROOT) / 'target/pty/cb12-counter-cost.json'
    dest.write_text(json.dumps(measurements, indent=2) + '\n')
    return session, problems


ROWS['cb12-death-card'] = cb12_death_card
ROWS['cb12-counter-frames'] = cb12_counter_frames


def cb12_counter_input_once(binary, ctx):
    import re
    root = Path(ctx.ROOT)
    home = root / 'target/pty/cb12-input'
    home.mkdir(parents=True, exist_ok=True)
    save = fresh_save(home)
    record = save.parent / 'counting.pk'
    subprocess.run([binary, '--headless', '--script', str(root / 'tests/cases/cb12-scent-burst.pk'),
                    '--frames', '20', '--every', '20', '--dump', str(save.parent / 'setup'),
                    '--save', str(save)], check=True, capture_output=True)
    session = ctx.Session([binary, '--save', str(save), '--record', str(record), '--no-title', '--mute'],
                          24, 80, ctx.env_for())
    session.type(b'?', settle=.1)  # Skip this fresh journey's unseen opening.
    session.type(b'r', settle=.1)
    session.type(b'\x1b[C', settle=.1)
    session.type(b'\x1b[A', settle=.1)
    session.type(b'\r', settle=.05)  # Spend24, starting a twenty-tick downward count.
    session.type(b'?', settle=.1)
    session.type(b'q')
    session.finish()
    problems = []
    ctx.common_checks(session, 0, problems)
    text = record.read_text()
    if len(re.findall(r'^t \d+ confirm$', text, re.M)) != 1:
        problems.append('confirm was replayed from the live input queue during a count')
    if len(re.findall(r'^t \d+ skip$', text, re.M)) != 2:
        problems.append('an ordinary one-shot key repeated during a counter batch')
    return session, problems


ROWS['cb12-counter-input-once'] = cb12_counter_input_once

# Keep the hand-timing matrix independent of earlier scripted strike rows.
import runpy
ROWS.update(runpy.run_path(str(Path(__file__).with_name('combo_pty.py')))['rows'](globals()))


def _cb13_home(ctx, name):
    root = Path(ctx.ROOT) / 'target' / 'pty' / name
    root.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix='home-', dir=root))
    home.chmod(0o755)
    env = ctx.env_for()
    env['HOME'] = str(home)
    return home, env


def cb13_menu_navigation(binary, ctx):
    """Every item, both tiers/sizes; legacy import never rewrites its source."""
    import re
    problems = []
    for tier in ('plain', 'rich'):
        for rows, cols in ((24, 80), (40, 120)):
            home, env = _cb13_home(ctx, 'cb13-menu-navigation')
            base = home / '.cub'
            (base / 'replays').mkdir(parents=True)
            legacy = (Path(ctx.ROOT) / 'tests/saves/cb13-v5.save').read_bytes()
            (base / 'save').write_bytes(legacy)
            (base / 'replays/walk.pk').write_text('pk 1\nseed 7\ntier plain\nsize 80x24\nt 0 right\nt 300 release\n')
            session = ctx.Session([binary, '--menu', '--mute', '--trace', '--tier', tier], rows, cols, env)
            session.type(b'\x1b[B ', settle=.15)  # New: seed page.
            session.type(b'\x1b', settle=.15)
            session.type(b'\x1b[B\x1b[B ', settle=.15)  # Load.
            session.type(b'\x1b', settle=.15)
            session.type(b'\x1b[B\x1b[B\x1b[B ', settle=.15)  # Playback.
            session.type(b'\x1b', settle=.15)
            session.type(b'\x1b[A ', settle=.15)  # Quit by selection, not q.
            session.finish()
            ctx.common_checks(session, 0, problems)
            for page in (0, 4, 1, 2):
                if not re.search(rb'menu ' + str(page).encode() + rb' row ', session.err):
                    problems.append('%s %dx%d never reached menu page %d' % (tier, cols, rows, page))
            if (base / 'save').read_bytes() != legacy:
                problems.append('legacy import altered its source')
            lines = (base / 'registry').read_text().splitlines()
            if len(lines) != 1 or lines[0].split('\t')[:2] != [str(base / 'save'), 'journey']:
                problems.append('legacy journey not indexed once')
    return session, problems


def cb13_menu_new_and_continue(binary, ctx):
    home, env = _cb13_home(ctx, 'cb13-menu-new')
    problems = []
    session = ctx.Session([binary, '--menu', '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    session.type(b' ', settle=.12)
    session.type(b'\x7f19\r', settle=.12)
    session.type(b' ', settle=.25)
    session.type(b'?', settle=.12)
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    saves = list((home / '.cub/saves').glob('*.save'))
    if len(saves) != 1 or not saves[0].read_text().startswith('CUB 9\nseed 19 difficulty 0\n'):
        problems.append('new seed/difficulty journey was not created in saves/')
        return session, problems
    if 'played_ms 0\n' in saves[0].read_text():
        problems.append('elapsed play time never advanced')
    session = ctx.Session([binary, '--menu', '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    session.type(b' ', settle=.25)  # Continue, now present.
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    if b'seed 19 tier plain' not in session.err:
        problems.append('Continue did not resume the registered journey')
    return session, problems


def cb13_menu_typed_save(binary, ctx):
    home, env = _cb13_home(ctx, 'cb13-menu-typed-save')
    path = home / 'outside registry' / 'winter.save'
    path.parent.mkdir()
    path.write_bytes((Path(ctx.ROOT) / 'tests/saves/cb13-v5.save').read_bytes())
    problems = []
    session = ctx.Session([binary, '--menu', '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    session.type(b'\x1b[B ', settle=.12)  # Load.
    session.type(b' ', settle=.12)  # Type a path.
    session.type(b'/missing-cb13.save\r', settle=.15)
    if b'registry_missing' not in session.out:
        problems.append('missing typed save was not refused by name')
    session.type(b'\x7f' * len('/missing-cb13.save') + str(path).encode() + b'\r', settle=.3)
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    index = home / '.cub/registry'
    if not index.is_file() or str(path) + '\tjourney\t7\t0\t0\t1\t' not in index.read_text():
        problems.append('typed absolute save path with spaces was not registered')
    if not path.read_text().startswith('CUB 9\n'):
        problems.append('loaded CUB 5 was not migrated on its next write')
    return session, problems


def cb13_menu_typed_playback(binary, ctx):
    home, env = _cb13_home(ctx, 'cb13-menu-typed-playback')
    replays = home / '.cub/replays'
    replays.mkdir(parents=True)
    path = replays / 'walk with spaces.pk'
    path.write_text('pk 1\nseed 7\ntier plain\nsize 80x24\nt 0 right\nt 300 release\n# recorded 1900-01-01T00:00:00Z\n# ending In progress\n')
    os.utime(path, (1793131200, 1793131200))  # The file date, never the embedded clock comment.
    problems = []
    forbidden_record = home / 'do-not-record-playback.pk'
    session = ctx.Session([binary, '--menu', '--mute', '--trace', '--tier', 'plain',
                           '--record', str(forbidden_record)], 24, 80, env)
    for data, settle in ((b'\x1b[B\x1b[B ', .15),
                         (b'\x1b[B ', .12),
                         (str(path).encode() + b'\r', .3),
                         (b'\x1b', .3),  # Escape from the actual --replay player.
                         (b'q', .08)):
        try:
            session.type(data, settle=settle)
        except OSError as error:
            problems.append('Playback exited before the menu returned: ' + str(error))
            break
    session.finish()
    ctx.common_checks(session, 0, problems)
    if b'1900-01-01' in session.out or b'2026-10-27' not in session.out:
        problems.append('Playback date came from archive bytes instead of file mtime')
    if b'seed 7 tier plain' not in session.err or session.err.count(b'menu 0 row ') < 2:
        problems.append('typed Playback did not run the replay and return to the fire')
    if (home / '.cub/registry').exists() or (home / '.cub/saves').exists() or forbidden_record.exists():
        problems.append('Playback created a save or recording')
    return session, problems


ROWS.update({'cb13-menu-navigation': cb13_menu_navigation,
             'cb13-menu-new-and-continue': cb13_menu_new_and_continue,
             'cb13-menu-typed-save': cb13_menu_typed_save,
             'cb13-menu-typed-playback': cb13_menu_typed_playback})


def cb13_registry_files(binary, ctx):
    """Two arbitrary paths, most-recent selection, and named strict refusals."""
    home, env = _cb13_home(ctx, 'cb13-registry-files')
    problems = []
    paths = [home / 'first.save', home / 'elsewhere with spaces' / 'second.save']
    for seed, path in zip((7, 23), paths):
        result = subprocess.run([binary, '--headless', '--seed', str(seed), '--frames', '1',
                                 '--save', str(path), '--dump', str(home / ('headless-' + str(seed)))],
                                env=env, capture_output=True)
        if result.returncode:
            problems.append('headless register failed: ' + result.stderr.decode())
    invalid = subprocess.run([binary, '--menu', '--save', str(home), '--mute'], env=env, capture_output=True)
    if invalid.returncode != 2 or b'save_io' not in invalid.stderr:
        problems.append('a directory passed to --save was silently ignored')
    index = home / '.cub/registry'
    if not index.exists():
        raise RuntimeError('save writes did not create the registry')
    lines = [line.split('\t') for line in index.read_text().splitlines()]
    if len(lines) != 2 or {line[0] for line in lines} != {str(p) for p in paths}:
        problems.append('arbitrary absolute paths did not round-trip')
    for line in lines:
        line[6] = '100' if line[0] == str(paths[0]) else '200'
    index.write_text(''.join('\t'.join(line) + '\n' for line in reversed(lines)))
    session = ctx.Session([binary, '--menu', '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    session.type(b' ', settle=.25)
    session.type(b'q')
    session.finish()
    ctx.common_checks(session, 0, problems)
    if b'seed 23 tier plain' not in session.err:
        problems.append('Continue selected file order rather than greatest last-played time')
    previous = index.read_bytes()
    stage = home / '.cub/registry.pending'
    stage.write_text('another writer')
    result = subprocess.run([binary, '--no-title', '--save', str(paths[0]), '--mute'], env=env, capture_output=True)
    if result.returncode != 2 or b'registry_busy' not in result.stderr or stage.read_text() != 'another writer' or index.read_bytes() != previous:
        problems.append('exclusive index staging did not preserve the previous index/writer')
    stage.unlink()  # This row owns the planted stage.
    failing = ctx.Session([binary, '--no-title', '--save', str(paths[0]), '--mute',
                           '--trace', '--save-delay', '2'], 24, 80, env)
    stage.write_text('another writer during commit')
    failing.type(b'?', settle=.2)  # Skip the unseen opening: a real persistent change.
    failing.finish()
    ctx.common_checks(failing, 2, problems)
    if b'registry_busy' not in failing.err or b'previous journey preserved' in failing.err:
        problems.append('post-replacement index failure did not distinguish a committed save')
    if 'opening 1\n' not in paths[0].read_text() or Path(str(paths[0]) + '.pending').exists():
        problems.append('post-replacement index failure lost the committed save or left its stage')
    if stage.read_text() != 'another writer during commit':
        problems.append('index failure removed the other writer stage')
    stage.unlink()
    index.write_text('malformed\n')
    result = subprocess.run([binary, '--menu', '--mute'], env=env, capture_output=True)
    if result.returncode != 2 or b'registry_line' not in result.stderr or index.read_text() != 'malformed\n':
        problems.append('malformed index was not refused by name without rewriting')
    return session, problems


ROWS['cb13-registry-files'] = cb13_registry_files


def _cb19_home(ctx, name, legacy=None):
    """A private HOME whose ~/.cub/save is `legacy` (the CUB 1 fixture,
    cb02's encoding, by default). Never the maintainer's ~/.cub/."""
    root = Path(ctx.ROOT) / 'target' / 'pty' / name
    root.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix='home-', dir=root))
    home.chmod(0o755)
    (home / '.cub').mkdir()
    data = legacy if legacy is not None else (Path(ctx.ROOT) / 'tests/saves/cub1.save').read_bytes()
    (home / '.cub' / 'save').write_bytes(data)
    env = ctx.env_for()
    env['HOME'] = str(home)
    return home, env, data


def _cb19_lines(err, needle):
    return [l for l in err.decode(errors='replace').splitlines() if needle in l]


def _cb19_menu(session, page, what, timeout=20):
    return feel_until(session, lambda r: r.get('menu') == page and 'area' not in r, what, timeout)


def _cb19_drawn(session, page, what):
    """The menu page traced twice: the first trace's frame is written
    before the second is traced (fire_menu traces, then writes)."""
    first = _cb19_menu(session, page, what)
    return feel_until(session, lambda r: r.get('menu') == page and 'area' not in r
                      and r['tick'] > first['tick'], what + ', drawn')


def _cb19_new_journey(session):
    """From the title: its key, New journey (Space), the seed and the
    difficulty accepted (Enter twice), play's first traced tick, then q."""
    session.type(b' ', settle=0)
    menu = _cb19_menu(session, 0, 'at the fire menu')
    session.type(b' ', settle=0)
    _cb19_menu(session, 4, 'at the seed page')
    session.type(b'\r', settle=0)
    _cb19_menu(session, 5, 'at the difficulty page')
    session.type(b'\r', settle=0)
    feel_until(session, lambda r: 'area' in r, 'in play')
    return menu


def _cb19_wrap(text, width):
    """mainmenu.wrap's greedy lines: words at spaces, a long word cut."""
    lines, line = [], ''
    for word in text.split():
        while len(word) > width:
            if line:
                lines.append(line)
                line = ''
            lines.append(word[:width])
            word = word[width:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= width:
            line += ' ' + word
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _cb19_on_title(screen, err, needle, problems):
    """The title shows the start's stderr line, wrapped as the card wraps it
    (68 columns at 80): every line of it on the screen."""
    lines = [l[len('cub: '):] for l in err.decode(errors='replace').splitlines() if needle in l]
    if len(lines) != 1:
        problems.append('no single start line to find on the title: %r' % lines)
        return
    for part in _cb19_wrap(lines[0], 68):
        if part not in screen:
            problems.append('the title lacks the line ' + repr(part))


def _cb19_reads(err):
    import re
    m = re.search(rb'this cub reads CUB 4 to CUB (\d+)', err)
    return int(m[1]) if m else None


def cb19_old_save_default(binary, ctx):
    """cub#91 A (b): the default start with a CUB 1 ~/.cub/save is never
    stopped. The file is kept as ~/.cub/save.cub1-old (a second as -old-2,
    never over the first), the title names the file, the version found, the
    versions this cub reads and what was done, its key lands on New journey,
    and that journey plays. A newer cub's save is never renamed (R-cb19-5)."""
    problems = []
    home, env, fixture = _cb19_home(ctx, 'cb19-old-save-default')
    base = home / '.cub'
    session = ctx.Session([binary, '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    try:
        _cb19_drawn(session, -1, 'on the title')
        screen = ctx.screen_text(binary, session.out)
        _cb19_on_title(screen, session.err, 'is a CUB 1 save', problems)
        if 'save.cub1-old' not in screen:
            problems.append('the title does not name the kept file')
        menu = _cb19_new_journey(session)
        if menu['row'] != 0:
            problems.append('the title key did not land on New journey (row %d)' % menu['row'])
    except FeelDelivery as error:
        problems.append('DELIVERY ' + str(error))
    finally:
        if not session.eof:
            session.type(b'q', settle=0)
        session.finish()
    ctx.common_checks(session, 0, problems)
    lines = _cb19_lines(session.err, 'is a CUB 1 save')
    if len(lines) != 1 or 'Kept as ~/.cub/save.cub1-old,' not in lines[0]:
        problems.append('not one line naming the kept file: %r' % lines)
    if (base / 'save').exists():
        problems.append('the old save is still at ~/.cub/save')
    if not (base / 'save.cub1-old').is_file() or (base / 'save.cub1-old').read_bytes() != fixture:
        problems.append('the old save was not kept byte for byte as save.cub1-old')
    current = _cb19_reads(session.err)
    saves = list((base / 'saves').glob('*.save')) if (base / 'saves').is_dir() else []
    if current is None or len(saves) != 1 or not saves[0].read_text().startswith('CUB %d\n' % current):
        problems.append('the offered new journey was not written as this cub\'s save')
    # A second old save, with a journey registered now: kept as -old-2, the
    # first never overwritten, the key on New journey past Continue.
    (base / 'save').write_bytes(fixture.replace(b'seed 7 ', b'seed 8 '))
    session = ctx.Session([binary, '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    try:
        _cb19_menu(session, -1, 'on the second title')
        session.type(b' ', settle=0)
        menu = _cb19_menu(session, 0, 'at the second fire menu')
        if menu['row'] != 1:
            problems.append('with Continue listed the key did not land on New journey (row %d)' % menu['row'])
    except FeelDelivery as error:
        problems.append('DELIVERY ' + str(error))
    finally:
        if not session.eof:
            session.type(b'q', settle=0)
        session.finish()
    ctx.common_checks(session, 0, problems)
    if not (base / 'save.cub1-old').is_file() or (base / 'save.cub1-old').read_bytes() != fixture:
        problems.append('the first kept save was overwritten')
    second = base / 'save.cub1-old-2'
    if not second.is_file() or b'seed 8 ' not in second.read_bytes():
        problems.append('the second old save was not kept as save.cub1-old-2')
    # R-cb19-5: a newer cub's save is left where it is, one warning.
    newer = b'CUB 99\nseed 7 difficulty 0\ncheck 1\n'
    (base / 'save').write_bytes(newer)
    session = ctx.Session([binary, '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    try:
        _cb19_menu(session, -1, 'on the third title')
    except FeelDelivery as error:
        problems.append('DELIVERY ' + str(error))
    finally:
        if not session.eof:
            session.type(b'q', settle=0)
        session.finish()
    ctx.common_checks(session, 0, problems)
    lines = _cb19_lines(session.err, 'is a CUB 99 save')
    if len(lines) != 1 or 'Left where it is' not in lines[0]:
        problems.append('the newer save had not one warning: %r' % lines)
    if (base / 'save').read_bytes() != newer or list(base.glob('save.cub99*')):
        problems.append('the newer save was moved or renamed')
    return session, problems


def cb19_old_save_named(binary, ctx):
    """cub#91 A (a): `--save NAME` with a CUB 1 ~/.cub/save starts NAME's
    journey; the legacy file is untouched and unregistered, with one warning
    line naming it and its version. A NAME that is itself too old is kept as
    NAME.cub1-old and the journey starts new at NAME (the ruling of
    2026-11-01)."""
    problems = []
    home, env, fixture = _cb19_home(ctx, 'cb19-old-save-named')
    base = home / '.cub'
    name = home / 'fresh.save'
    session = ctx.Session([binary, '--save', str(name), '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    try:
        _cb19_menu(session, -1, 'on the title')
        _cb19_new_journey(session)
    except FeelDelivery as error:
        problems.append('DELIVERY ' + str(error))
    finally:
        if not session.eof:
            session.type(b'q', settle=0)
        session.finish()
    ctx.common_checks(session, 0, problems)
    lines = _cb19_lines(session.err, 'is a CUB 1 save')
    if len(lines) != 1 or '~/.cub/save' not in lines[0] or 'Left where it is' not in lines[0] \
            or 'this cub reads CUB 4 to CUB' not in lines[0]:
        problems.append('not one warning naming the legacy file and its version: %r' % lines)
    if (base / 'save').read_bytes() != fixture or list(base.glob('save.cub*')):
        problems.append('the legacy save was touched')
    current = _cb19_reads(session.err)
    if current is None or not name.is_file() or not name.read_text().startswith('CUB %d\n' % current):
        problems.append('--save NAME did not start its journey')
    index = base / 'registry'
    if not index.is_file() or str(base / 'save') in index.read_text():
        problems.append('the legacy save was registered, or nothing was')
    # NAME itself too old: kept beside itself, the journey new at its name.
    old = home / 'old.save'
    old.write_bytes(fixture)
    session = ctx.Session([binary, '--save', str(old), '--mute', '--trace', '--tier', 'plain'], 24, 80, env)
    try:
        _cb19_drawn(session, -1, 'on the title for an old NAME')
        screen = ctx.screen_text(binary, session.out)
        _cb19_on_title(screen, session.err, 'old.save is a CUB 1 save', problems)
        _cb19_new_journey(session)
    except FeelDelivery as error:
        problems.append('DELIVERY ' + str(error))
    finally:
        if not session.eof:
            session.type(b'q', settle=0)
        session.finish()
    ctx.common_checks(session, 0, problems)
    kept = home / 'old.save.cub1-old'
    if not kept.is_file() or kept.read_bytes() != fixture:
        problems.append('the old NAME was not kept byte for byte')
    if current is None or not old.is_file() or not old.read_text().startswith('CUB %d\n' % current):
        problems.append('the new journey did not start at the old NAME')
    if (base / 'save').read_bytes() != fixture:
        problems.append('the legacy save was touched by the second start')
    return session, problems


ROWS.update({'cb19-old-save-default': cb19_old_save_default,
             'cb19-old-save-named': cb19_old_save_named})

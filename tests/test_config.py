"""config.py: settings saved before a preset was removed still run. Tests: python -I tests/test_config.py"""
import os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import acls, config


class RemovedPreset(unittest.TestCase):
    def test_agent_made_with_a_removed_preset_keeps_its_worker(self):
        """Groq, xAI and Mistral left the Settings page on 12-15. An agent someone made with one keeps working: its
        address and model are its own settings, and an unknown preset reads as no preset (Settings shows "Custom")."""
        agent = dict(name='gq', preset='groq', connect='direct', base_url='https://api.groq.com/openai/v1/', api_model='m', keys=['GQ'])
        with mock.patch.object(config, 'keys', return_value={'GQ': 'k'}):   # never this PC's keys.json
            w = config.workers(dict(config.DEFAULTS, agents=[agent]))['gq']
        self.assertNotIn('groq', config.PRESETS)
        self.assertEqual((w['url'], w['api_model'], w['key']), ('https://api.groq.com/openai/v1/chat/completions', 'm', 'k'))


class SetUpRepos(unittest.TestCase):
    def test_an_old_cpp_clone_is_brought_up_to_main(self):
        """Set up repos fast-forwards state/cpp to the newest main when it sits on a clean main (PVCPC's #35); a
        detached or changed checkout is the fleet's (fresh_checkout keeps it detached at a batch's commit) and is left
        alone. A failed update is said and Set up repos goes on."""
        for branch, status, fail, moved in (('main\n', '', '', True), ('\n', '', '', False),
                                            ('main\n', ' M src/a.cpp\n', '', False), ('main\n', '', 'merge', True)):
            calls, said = [], []

            def git(*a, cwd=None, timeout=1800):
                calls.append(a[0])
                if a[0] == fail:
                    raise RuntimeError('git merge: Not possible to fast-forward, aborting.')
                return {'branch': branch, 'status': status}.get(a[0], '')
            with mock.patch.object(config, 'git', git):
                config.cpp_to_main(said.append)
            self.assertEqual(('fetch' in calls, 'merge' in calls), (moved, moved), (branch, status))
            self.assertEqual(bool(said), moved)
            if fail:
                self.assertIn('Not possible to fast-forward', said[-1])



class FixItForMe(unittest.TestCase):
    def test_plan_names_owner_and_accounts_by_sid_and_skips_what_needs_an_ok(self):
        """Fix it for me's plan: the owner and the accounts by SID, and nothing for a changed program or a folder that
        isn't there (those want your OK, not a fix)."""
        with mock.patch.object(acls, 'my_sid', return_value='S-1-5-21-9-9-9-1001'):
            plan = acls.acl_plan([['C:/a', ['Authenticated Users', 'PC\\Sandbox', 'S-1-5-21-1-2-3-500 (owner)']],
                                  ['C:/b', ['(changed)']], ['C:/c', ["Users (may make it: it isn't there)"]]])
        self.assertEqual(plan, [('C:/a', 'S-1-5-21-9-9-9-1001', ['S-1-5-11', 'PC\\Sandbox'],
                                 'make you the owner instead of S-1-5-21-1-2-3-500 and take write access away from '
                                 'Authenticated Users, PC\\Sandbox')])

    def test_a_list_that_changed_since_the_page_showed_it_is_refused(self):
        with mock.patch.object(acls, 'acl_open', return_value=[('C:/a', ['Users'])]):
            with self.assertRaises(ValueError):
                acls.acl_fix([['C:/b', ['Users']]])
            self.assertEqual(acls.acl_fix([['C:/a', ['Users']]]), ['C:\\a: take write access away from Users'])

    @unittest.skipUnless(os.name == 'nt', 'Windows permissions')
    def test_the_fix_takes_write_access_away_on_a_real_folder(self):
        d = tempfile.mkdtemp().replace('\\', '/')
        try:
            subprocess.run([config.WINDIR + '\\System32\\icacls.exe', d, '/grant', '*S-1-5-32-545:(OI)(CI)M', '/Q'],
                           capture_output=True, check=True)
            mine = lambda: [x for x in acls.acl_open([d]) if x[0].rstrip('/') == d]
            self.assertIn('Users', mine()[0][1])   # (a runner may list more accounts: the fix takes each away)
            for p, owner, who, _ in acls.acl_plan(mine()):
                r = subprocess.run([config.WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', '-NoProfile',
                                    '-NonInteractive', '-Command', acls.FIX_PS], capture_output=True, text=True,
                                   env=dict(os.environ, LSC4_PATH=p, LSC4_OWNER=owner, LSC4_WHO='|'.join(who)))
                self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn('Users', sum((who for _, who in mine()), []))
        finally:
            shutil.rmtree(d, ignore_errors=True)


    @unittest.skipUnless(os.name == 'nt', 'Windows permissions')
    def test_an_account_that_no_longer_exists_is_not_listed(self):
        """A drive from an old PC keeps its old accounts on its folders (bare S-1-5-21-... numbers): nobody can sign
        in as them, so they aren't listed; a real group beside them still is."""
        if acls.domain_joined():
            self.skipTest('on a domain PC an unknown account still counts')
        d, dead = tempfile.mkdtemp().replace('\\', '/'), 'S-1-5-21-1690328379-452085054-169320851-1001'
        try:
            # (icacls can't name an account that's gone: .NET's SecurityIdentifier can)
            ps = ('$i = Get-Item -LiteralPath $env:D; $a = $i.GetAccessControl("Access"); foreach ($w in $env:WHO.Split("|")) { $a.AddAccessRule((New-Object '
                  'Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier $w), '
                  '"Modify", "Allow"))) }; $i.SetAccessControl($a)')
            subprocess.run([config.WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', '-NoProfile',
                            '-NonInteractive', '-Command', ps], capture_output=True, check=True,
                           env=dict(os.environ, D=d, WHO=dead + '|S-1-5-11'))
            who = acls.who_may(d, acls.CHANGE, lambda sid: not acls.other(sid, acls.my_sid()))
            self.assertIn('Authenticated Users', who)
            self.assertFalse([w for w in who if w.startswith('S-1-5-21-')], who)
        finally:
            shutil.rmtree(d, ignore_errors=True)

if __name__ == '__main__':
    unittest.main()

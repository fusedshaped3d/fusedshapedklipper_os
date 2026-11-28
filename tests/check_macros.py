#!/usr/bin/env python3
"""Parse every Fused macro the way Klipper does: '#' starts a comment anywhere on a
line, then each gcode template goes through Jinja with Klipper's delimiters and each
variable_ value must be a Python literal. Run before every push: python3 tests/check_macros.py"""
import ast, configparser, glob, os, sys, jinja2
root = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'klipper')
env = jinja2.Environment('{%', '%}', '{', '}')
bad = 0
for f in sorted(glob.glob(os.path.join(root, '**', '*.cfg*'), recursive=True)):
    lines = []
    for l in open(f, encoding='utf-8'):
        p = l.find('#')
        lines.append(l[:p] + '\n' if p >= 0 else l)
    cp = configparser.RawConfigParser(strict=False, inline_comment_prefixes=(';', '#'))
    try:
        cp.read_string(''.join(lines))
    except Exception as e:
        bad += 1; print(f'{os.path.basename(f)}: {e}'); continue
    for s in cp.sections():
        for k in cp.options(s):
            v = cp.get(s, k)
            if k == 'gcode' or k.endswith('_gcode'):
                try: env.parse(v)
                except Exception as e: bad += 1; print(f'{os.path.basename(f)} [{s}] {k}: {e}')
            elif k.startswith('variable_') and s.startswith('gcode_macro'):
                try: ast.literal_eval(v)
                except Exception as e: bad += 1; print(f'{os.path.basename(f)} [{s}] {k} = {v!r}: not a literal')
print('macro check:', 'OK' if not bad else f'{bad} problem(s)')
sys.exit(1 if bad else 0)

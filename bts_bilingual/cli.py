"""命令行入口：双击时显示菜单，也可以直接带命令运行。"""
import argparse
import os
import sys
import time

from . import __version__
from .patch import Error, Patch, generate, is_game, patch_path, running


def find_game(given):
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0]))
    for p in [given] if given else [here, os.path.dirname(here), os.getcwd()]:
        if is_game(p):
            return os.path.abspath(p)
    raise Error('没有找到游戏。请把本程序放到 BeyondTwoSouls_Steam.exe 所在的文件夹，再重新运行。')


def progress(stage, done, total):
    if sys.stdout.isatty():
        print('\r  %s %d/%d ' % (stage, done, total), end='\n' if done == total else '', flush=True)
    elif done == total:
        print('  %s %d/%d' % (stage, done, total), flush=True)


def describe(game):
    if not os.path.exists(patch_path(game)):
        return None, '未安装'
    old, new, other = s = Patch(game).state()
    if other:
        text = '有 %d 处与备份不符（游戏可能更新过）' % other
    elif not new:
        text = '未安装（原版字幕）'
    elif not old:
        text = '已安装'
    else:
        text = '安装不完整（%d/%d）' % (new, old + new)
    return s, text


def guard():
    if running():
        raise Error('游戏正在运行，请先退出游戏。')


def install(game, jobs):
    guard()
    path = patch_path(game)
    state, _ = describe(game)
    if state and state[2]:
        # 游戏更新或验证过文件：只有确认没有残留的双语数据时，才能作废旧备份
        if state[1]:
            raise Error('游戏文件与备份不符，且仍有旧的双语数据。\n请先在 Steam 里“验证游戏文件的完整性”，再重新安装。')
        os.replace(path, path + '.old')
        state = None
    if state is None:
        print('正在从本机游戏文件生成双语字幕，通常需要几分钟…')
        t = time.time()
        texts, fonts = generate(game, path, jobs=jobs, progress=progress)
        print('  已生成 %d 条字幕、%d 套字体，用时 %d 秒' % (texts, fonts, time.time() - t))
    guard()
    patch = Patch(game)
    patch.install()
    if patch.state()[:1] + patch.state()[2:] != (0, 0):
        raise Error('写入后校验未通过，请重新运行安装，或在 Steam 里验证文件完整性。')
    print('安装完成。请在游戏设置里把字幕语言设为“简体中文”，并开启字幕。')


def uninstall(game):
    guard()
    state, text = describe(game)
    if state is None:
        raise Error('没有找到备份（%s），无法还原。\n可在 Steam 里“验证游戏文件的完整性”恢复原版。' % patch_path(game))
    if state[2]:
        raise Error(text + '，未做任何修改。\n可在 Steam 里“验证游戏文件的完整性”恢复原版。')
    patch = Patch(game)
    patch.uninstall()
    if patch.state()[1:] != (0, 0):
        raise Error('还原后校验未通过，请在 Steam 里验证文件完整性。')
    print('已还原为原版字幕。')


def menu(game, jobs):
    print('游戏目录：%s\n当前状态：%s\n' % (game, describe(game)[1]))
    print('  1  安装双语字幕\n  2  还原原版字幕\n  0  退出\n')
    choice = input('请输入数字后按回车：').strip()
    if choice == '1':
        install(game, jobs)
    elif choice == '2':
        uninstall(game)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(errors='replace') if s.isatty() else s.reconfigure(encoding='utf-8')
    a = argparse.ArgumentParser(prog='BeyondBilingual', description='《超凡双生》Steam 版中英双语字幕')
    a.add_argument('command', nargs='?', choices=['install', 'uninstall', 'status'], help='不填则显示菜单')
    a.add_argument('--game', help='游戏目录，默认为本程序所在的文件夹')
    a.add_argument('--jobs', type=int, help='生成时使用的进程数')
    a.add_argument('--version', action='version', version=__version__)
    o = a.parse_args()
    print('《超凡双生》中英双语字幕 %s\n' % __version__)
    code = 0
    try:
        game = find_game(o.game)
        if o.command == 'install':
            install(game, o.jobs)
        elif o.command == 'uninstall':
            uninstall(game)
        elif o.command == 'status':
            print(describe(game)[1])
        else:
            menu(game, o.jobs)
    except PermissionError as e:
        print('\n没有写入权限：%s\n请右键本程序，选择“以管理员身份运行”。' % e.filename)
        code = 1
    except (Error, ValueError, OSError) as e:
        print('\n%s' % e)
        code = 1
    except KeyboardInterrupt:
        print('\n已取消。')
        code = 1
    if not o.command and sys.stdin.isatty():
        input('\n按回车键退出…')
    return code

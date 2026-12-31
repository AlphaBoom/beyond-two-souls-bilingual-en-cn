# beyond-two-souls-bilingual-en-cn

《超凡双生》（BEYOND: Two Souls）Steam 版中英双语字幕：英文在上、字号较大，中文在下、字号较小，两种语言同屏显示。语音不变。

本项目不附带任何游戏资源。安装程序读取你自己的游戏文件，在本机生成双语字幕和字体，再写回游戏。

## 安装

1. 从 [Releases](https://github.com/AlphaBoom/beyond-two-souls-bilingual-en-cn/releases/latest) 下载 `BeyondTwoSouls-Bilingual-EN-CN.zip` 并解压。
2. 退出游戏，把 `BeyondBilingual.exe` 放到游戏文件夹，也就是 `BeyondTwoSouls_Steam.exe` 所在的位置。
3. 双击运行，输入 `1` 后按回车。首次安装需要生成字幕，通常几分钟内完成，会占用约 130 MB 空间。
4. 在游戏设置里把字幕语言设为“简体中文”，并开启字幕。

不需要安装 Python。程序没有代码签名，Windows 可能会提示“未知发布者”。

最近一次验证的游戏版本：Steam build 5117920。

## 还原与更新

- 还原原版字幕：再次运行程序，输入 `2`。
- 游戏更新，或在 Steam 里验证过文件后，双语字幕会失效，重新安装一次即可。
- 游戏文件夹里的 `双语字幕MOD\patch.zip` 保存了被改动部分的原始数据，还原时需要，请勿删除，也不要公开分享。

也可以用命令行运行：

```
BeyondBilingual.exe install | uninstall | status [--game 游戏目录]
```

## 修改的内容

| 内容 | 说明 |
| --- | --- |
| 简体中文字幕 | 改为“英文 + 中文”两行，过长的句子会自动折行 |
| 克罗地亚语、匈牙利语等语言的文本 | 双语文本变长，占用了这些语言的空间，它们的字幕会残缺 |
| 简体中文字幕字体 | 用游戏自带的字形重排图集，加入大号英文和缩小的中文 |

主菜单和设置界面的文字不变。

## 从源码运行

需要 Python 3.13：

```
pip install -r requirements.txt
python run.py install --game "游戏目录"
python -m unittest discover -s tests
```

运行测试前，需要把 `PYTHONPATH` 设为仓库根目录。

| 文件 | 作用 |
| --- | --- |
| `bts_bilingual/archive.py` | 读取 BigFile 档案，重新压缩并校验容器 |
| `bts_bilingual/text.py` | 解析文本表，合并中英文 |
| `bts_bilingual/font.py` | 重建字幕字体和图集 |
| `bts_bilingual/patch.py` | 生成备份，安装与还原 |

## 发布新版本

修改 `bts_bilingual/__init__.py` 里的版本号并提交，再推送对应的标签（例如 `v1.0.1`），工作流会自动构建并发布到 Release。

## 声明

这是非官方的玩家作品，与 Quantic Dream 无关。游戏及其文本、字体、图像的权利归各自的权利人所有。本仓库的代码使用 [MIT 许可证](LICENSE)。

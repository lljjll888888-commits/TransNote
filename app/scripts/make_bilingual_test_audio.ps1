<#
  生成"双语课堂"测试音频（英语 + 中文），用来验证「语言课：主语言 + 第二语言」真的在工作。

  为什么要造音频：用户要验的场景是"英语课里老师夹杂中文讲解"，但本机没有这样的现成素材，
  而验证"会不会跟着老师换语言"必须有**真的两种语言交替**的语音。
  本机装了 Microsoft Zira（en-US）与 Microsoft Huihui（zh-CN）两个语音，正好能造。

  为什么是两个文件再拼：拼的时候才知道中英分界在**第几秒**，
  断言才能说"中文那一段确实被当成中文转写了"，而不是含糊地看整体。

  用法：powershell -File app\scripts\make_bilingual_test_audio.ps1 -OutDir <目录> [-Seconds 50]
  产物：<目录>\en.wav、<目录>\zh.wav
#>
param(
    [Parameter(Mandatory = $true)][string]$OutDir,
    [int]$Seconds = 50
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech

if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Path $OutDir | Out-Null }

$enTexts = @(
    "Today we will study the French Revolution and its main causes.",
    "The revolution began in seventeen eighty nine in Paris.",
    "Please open your book at page thirty one.",
    "We will compare the French and the American revolutions.",
    "Write down the definition of feudalism in your notebook.",
    "Remember that the exam will include this chapter.",
    "Now look at the map on the screen, please.",
    "The king called the Estates General in May of that year."
)
$zhTexts = @(
    "同学们，请把书翻到第三十一页。",
    "这节课我们讲法国大革命的原因。",
    "注意力集中一点，这个知识点考试会考。",
    "再讲一遍，同学们跟着我读一遍这个定义。",
    "大家看屏幕上的这张地图。",
    "这个内容下节课我们还会再讲一次。",
    "请把笔记做完整，考试前要复习。",
    "好，我们继续看下一个问题。"
)

function New-Block {
    param([string]$Voice, [string[]]$Texts, [string]$Path, [int]$TargetSec)
    $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $s.SelectVoice($Voice)
    $s.Rate = 0
    $s.SetOutputToWaveFile($Path)
    $i = 0
    while ($true) {
        $s.Speak($Texts[$i % $Texts.Count])
        $i++
        $sec = (Get-Item $Path).Length / 32000.0   # 16kHz 16bit mono 由 SAPI 按语音格式写；用实测值兜底
        if ($sec -ge $TargetSec -or $i -ge 60) { break }
    }
    $s.SetOutputToNull()
    $s.Dispose()
    return $Path
}

Write-Host "英语块…"
New-Block -Voice 'Microsoft Zira Desktop' -Texts $enTexts -Path (Join-Path $OutDir 'en.wav') -TargetSec $Seconds | Out-Null

Write-Host "中文块…"
New-Block -Voice 'Microsoft Huihui Desktop' -Texts $zhTexts -Path (Join-Path $OutDir 'zh.wav') -TargetSec $Seconds | Out-Null

Write-Host "生成完毕：$OutDir\en.wav、$OutDir\zh.wav"

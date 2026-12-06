#!/bin/bash
f=$1; b=$(basename ${f%.MOV}); D=$2; FF=${FFMPEG:-ffmpeg}
if [ $b = IMG_4795 ] || [ $b = IMG_4796 ]; then VF="scale=-2:1920,fps=30,format=yuv420p"; else VF="zscale=w=1920:h=1080:t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"; fi
$FF -hide_banner -loglevel error -y -i "$f" -map 0:v:0 -map 0:a:0? -vf "$VF" -c:v libx264 -preset fast -crf 18 -threads 5 -c:a aac -b:a 160k -movflags +faststart $D/proxy/$b.mp4 && echo done $b || echo FAIL $b

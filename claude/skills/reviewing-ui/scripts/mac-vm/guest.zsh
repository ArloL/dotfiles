# The helpers of a batch, in the guest; B is the bundle id of the app to drive
mkdir -p ~/t; cd ~/t; setopt null_glob
D(){ ./drive "$B" "$@"; }
A(){ ./drive any "$@"; }                       # whatever app is in front
K(){ D key "$@"; sleep ${W:-1}; }
C(){ D click "$@"; sleep 1; }
# P <name> [x,y,w,h]: a picture, one pixel per point
P(){ screencapture -x -R${2:-0,0,1600,1000} /tmp/s-$1.png; sips --resampleWidth ${${(s:,:)2}[3]:-1600} /tmp/s-$1.png >/dev/null; }

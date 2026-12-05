"""Hash-pinned production adapter for the frozen V656 snapshot/comparator cores."""
import argparse
import ast
import base64
import copy
import hashlib
import json
import os
import pathlib
import sys
import zlib
import types

SNAPSHOT_SHA256 = "50042e7a7d9b77cba198341cb573bae951809b3c4056f0cb558fe7f980faeb56"
COMPARE_SHA256 = "de4d6a6ad06b90f77c9fd2bc22af923701370a0b8b23d16bf839557d7183522e"
SNAPSHOT_B85 = 'c-qZ7{d3zkvcG30{{zB%9g;PzbMEyr9k;wW#a7S0I#QmcG_R+pVJH%oSo1?6NZV?j|M%O)2MK=3NjrCQ>C`5G#bUp(yI8=6VVu)~=1G)BtcU`K_?t~mH-15nvozilmijxk%?d_tvYbRLi(x1vZ}#*5xgt5;Qa@*Y%tnS`JbxA?yDTq=pKo^1O{<Qz&*-afs%8i%iYTGPXCy4@ZW=_1A6M<I&$e;2uG+t_EUg+Dt3G#r(ST!Fa7$~nY!9H%pPgO2oBrs{FaI$iF8R}+Up;^J!(?%Gp?Y4PoIHQ_W_JGW>fIch<ooXh)SJm-d_G=`y~X(T)da^r89NjhV^Nkeul_b1VuZi==_d1nEG=kSc*TB4vD+_;tq%DJ)ZLIYD~RWXbX{&d@AUaI0{?P9Vw7B$DGF$k=UHx<*$x`fuORlf`(m4=pa#^&ItoLYa=j=mkvp14H&Nghu!?CT-_M_g6qm{q>&}l$YRiRS{fI>=EBrK|V#on)jBwqM#)Yo{IaRbM^AtF*M!k|5r$o#fh5nwAugSNszBxG|M?`co3Q`D}4Fe!t{8tSnQIKbH{P7SuQBd@e!HV3vwNE8iHW$IIL+(hF$`zu5Cd{%AA-7_%c!w0_E~a+RDoY)Eje2ze<$7OG)+;wY0s<2|VYGhr4NZeAlr!xS*gm!lp9N859Hd)rlhL{OtuH5SN{WDaH?XS<YUv=gjs1jB!orL+OOFLGk!aDz5Le*C7#LKHyVf`C8WVl+g95e#h$rz2MV)b@!vI0X$Uxa~=oTFc1OGkBL95ZuGENM;`X1@XDq%_qfH(yP&=1UdJZ#s>>GY~c4FXCfyiD?i-E2n#*U+u@2^ERu2AAqt<|%xGr2jUu<#ax)_7at{o326vqyHU+WwK+I=1v^&w|U{+(mit*Ia13gcz?gha^_lwgYNIt05F=eGN&H5aQ6p@835|Xadz*eekwZbk=zwVS==0dYiJHEj5d@Ny>!VqF=AUEJhs(l!X9nugPg7*{8(lM^&;?~g~fk@-=w+b9ntzVRn#!RVUgQtbsVJX=XUsi4<{$w;Ol-}Yn`1Jr9fpA5)7yH6lM03L*s)1zOx=4<#ZSOKokssct3nFY#4_|&EBT;^AO`uN&^fA);2?L7p_6t2_0rrfawfoY=jXOY|CFWKHeFk58z7WSclt2EHlnudl$3$f+Qs?2$Dj4bPkw&q#FV&WN`^z=v^8;$Uv@SA!!9V3lDso82q9&rAzY%uuIvH7cMcX%*J>EcNKXH$a*NxZG3d{g26Sdb0poGTTGx3E0xHs1t1zWfE}Z`cR8QW&VIB&^4K9}!l#$Ow$T>IVO!z8u;Al!w+qHY4i8(VyI;U0sGkU=L7Bs*cgQZ!ei7!S)_^qd0w4&5L}U+U64D&f7C`!)XdFjrNOv?vQzq*YxhJel7!v2ht_ikfdW*cSqc|$|BCSNk0+vCvST0W-a<bxK*~6WdL&`<1I={1Jhz>H)6ihe~&HHT>Q-Ur^S7~;SI0Zwa8(IY0#83BDog3Pn@QQO<k!%gJxorT(G(}lL`tui3BkK*sO@k7okh@4`+H2q<gx{Ptf{A4gF;9<+C<s`Ji=s<fO^c0|jo)3hJw+6vzmLLV3x4?KhUSoe=2-%sJ_bBMT#ZpD4F93M0D#-H$d>ek9k@!#OEGDAvRd^4LO(fz6uo!s<qGgvbpzaHT8xldkLO^Pzztq=9c>KTCSMVm_1EZx;T*ZO5*r)n6N&?qISvPyH11C|QNRc{XP);7&K~Ri<Z*?15CN<0#6DKpoHR)KKm%}x7LGJ%Sn|!9_&Xko9m2P*ZV9?Y;~Kars;w-27I&WRG)rj}7+lTs>HFJTQ$S87Z~#s^Nj(@|Q^xxg-G~tsz<&WT;HGGL7v+#RfOD)oF$OJVD9Y=)eZbT4n~70JEivPX&?fx_rx&pDtR>F;kXiDeIC=}etqyOHby7d{3i?n~`G<|$rvphS<SGQ&u40EAkP!xlAg+b&;3}X5ci`e;>Iq3Q%#S*Uoxxl|F4o<2QXxYuH`J!HYXZC9nzp?(B?!-)B%rxM1{-sQ0G6vp#Ns7^aNXB864uDi;bMcODX69z6{@sK2+J}gx<aQVqdAylmKA7?K4bTxYjA^brMkfww^(Z^T-4dO$@&{5j3VD_(gX_7&%;WR7|U)9R$I-OPZnf8na?k0Q?j@oPv_&a1%6-7XIEqXbv5~Eaz(BuZzp436oAk1x$&j=a1xnKuYMk$xfowB8gt%XE-uK~Y&yT3FD6sKI~~8BU(6N<7QdRDEeIAcUXSM!%hn+wj+B1vg=-N3g|h(DwQO*)jc8Uw4kkx~@k}TeVnCG|iA1*8tL@TAk^0y$B^!VJD+Irk`C>DQVib3@%>i!MSiLg!;9WuEFpj!So*N8T&@WuGR`fCI%tXhgaJ+C|p7xb&AVH@--{QvzTEP>IPU!qtMvxzgLQQ?LV`W_MI+KzZ1dvJt;5s>8j4GcVp~ZqNO?=f#qD}70P$W7au|hna3|gNaAKPm!O<j7h#dkC>BHa1zC$o}-d0LCmtVMjPSnHxyq^*|H+u?>~21e**zLY6kj?t<a41sE?@Om2g;d=H4K*jME=@iIELKx)z#pHS-;l+qs8$B6M&*d0a<XjWG30J8}X4mJFYx4SMZ85{v%>QFaa}Wk9q-pJja^9ys^g7aE@^46eqZG8a%UHzaCkK%j2aW-08OJzN^+S;ML4XeU=G=GC!GUgQ?tz=DkPA(S=7y$JXx*a^JCHsW83!dM$$mm)J!0wbVK^;`V0QmN2PDD=#U~s&Jn;4)T8Gh(UId#N2OC0T<=Wf%c_HU<Syg<a)b1d%qR>8rWjrhK`u1<(TBBPhw!=J@K!$7qG5~NBY4I7hkyA*pDWnS!oNE+XuQq#-VW369mCWDJ-@ta8=qHt5Pxx#xRBf(ZihKZvhxfXtt@HcY>T<EA!EJ+qV5CilR)-Df!bx5b`;f4F0rf>d{yw{$_HI&vQ3DPF@@{@P{hOt&FM!)T*-9*m@&Sj~U`05_vx~{ukGfBMg87d4Ff)xdDb@qMyo~8*nnJ(P3m4&a87_BNM&%1QAsj;G_n_z{`XU1R?V3*q|L?US0a^#rei_ho6TxY!ItZxr1P;oA0Vjai3asJ%53Km_4S{W*R4$@|lg^av@_HgwHPnb$!;YH&DtyU|Xo{1mmcw@BokyDu%^PwST~g9_co~=YX|yY)ltovz#uJn<IY;I{yiTPWSTz@JS$1F~p$W{b!6Rt-It<>{r5gth?Yu09G5|&Atw0{cI8h7b^@-N0gk6meD_`=i)GzryWXPImI-<Ob=>34b;*iIAkx2}9QNlPe9`jAfC8-!@kiO@T=*!^!x$F<}%8C1OpWk6J&&mP_)cKTM(i_PJCz~hFEd~<*Axg@`i(wBJTWuhNpM~m9%LG!#02~1gBFs;!9v1j9$INe?G=Qgby|4&9?Jh!*y3WFV)zFj#DJ0D?Y>SPcTCtyQO2`WwysAkkU$EH6JR1!g4+7ANxd{9qfGmr*v8vEgZe{F>h9FD$Hu;wtzfz>M3AOeCs~FVtkdb(mgmiPkt2Ml6AIRZqsdAarO`*d7WQ!V<bu9<woRtg?i2JadIx^>8S(meL(<+j1L*o4Xigida$Sq%d>UMuetF%&75j-D{5<veQP#`W=t0piWhqVoZlg|qV0Xk&(U6jn>CYtOZ)u^#66NeB0ksNP4|20-Fq#~s*mOdczT4cI-ADj0Dke=~+GakO>0av}5Xw`H;JaF`FAJFT9^x&BvmcWxf%*UgCbc1UW*X_$Bc&!u{;&sJ4d;`?3Pzbc<YH9K?Br~Hb8e^?uxoYx=fc#RV7X{2{aoVgnUCiE-v+K!tF(E%)PTmvqNWU>g48WG%5<+c&gT*E7BB_SPl2Y9Q#4lXAg1TzeMqjRaOHQ0!4P}}7cYeg{3TD5qK0~M@e}}hqR`a@{Ud7fW0G7<lB#-@fQ=Ouas-JWe0eD8Rf24ij6%0tiA<LDm=)ta+E4y2AYL?YkyyhFTMs2TKtM6W!!RoSFzf|S66~9004Ag7c<QQvq;ssb$hhxU$;3b=0+?P~woPWeiDj@uh=6H5bA_fj2*tYN1P`D!DBJ^P=imV{$0rCd+w`7<Di|yHApl61x;zNKe=>dHF{zFlu-Fq;@0W;z62-;F!@{g4O)~`5F`iji~iUy@x<58kTp;Ur}ctef^$@bISa5D$W@t&9;X0(1uJy#7M<4>Oi(e^>An^ki`_i;_PMlyrLML)%rLG<spMiI7a^IvEJ{pzo-gxw)KR3aL_HLF+{z#zheChqpLGB}%KjXB@~3EH~B+bpFsMQ#fPMn<<vLQvF(V~l>uqSVr(Kw#G^C`|k%jtJ#APY3TaFc!3~rCL{Jqxt-df3@Z{Z?|e}Jy*tkQM$F;fCl}22Me5<pO(+T1TG#}JBTyZ33dZZE{zmJj^?Pj-Uh4^1l)Rv+e5)0$axi*V27sh{yUQ5OB9$M#AQhNec~VCAj2>C@j_(ugfkp?=}W4OrfrwTqu(Y(`~B~bM;*SRd|LMvk|#`{{q#k9BQOlydeOok^d6vL$gQc%C_PWX^dOFsr~m^9C=F?79HLrUQ}bF&v*RV+qg%g5J4;!xL$r4iwt6O^p3AKI*BZ9-TFxDFS9w+A7F`sSTlr}Vl3%OCks<L@yrl5N+bozP-(lesOB!0@_T7O*+Kv5W9r^@g`l*FKmnIj1xpG8HU^Z8c3=KKwNRWGht;J!X-9xz?qDCy63iH5LZAD2Lx4JR1H;EO*HDjIG&7SMP!GlJ%*BbeTBpe?w)O55*l?O6cPm{%;^zp0=+{%5tCw_=8vn1y1rty@q=u5nBqcl`f#cy-<9Y0nxx95n!fn8Hx?$OZfF-EM!Fn5VBB#zAG*Q=3vgvTtAb_-!x=6}K2J-CHTl9>)R;JArrOfSwh;!><0x8>nbOvI;VK*h#O%VbS+m@NUj9Z_i7JzGiTKCbci`E2T)&8Ca-<#g`79WO4d4=gM50MCI198}l`hnS#E(;>zY{4hnlHB93OxjcdoZocr%trt1Bk4)PfcHu8vllfo)qNZ!sW&i^a=)6i2H5aN3!Z@^4Rei%~!pW>kLi;SGOmm8dDX@!5aYUQn7n4DQrez)}yj`AXT$@7-+dKE;K4aki#;s}Q*n}4XLxZs7ruf<i&rbin>YmKB<6yNZBL0+gdHSc7>n?TQuo_5|VG-BF2S}zm)R)bp7U%YCJYQH}F*2SLv<us;wt@D@T-0c~&&F-1XKhRg1@5m{jZL7i+tNhPUfr>Bx8tt1b{7#|8b!Z~3JqQ|wN)6yqK%}G&m7#&N`G8D+S{-JwK@DLHqVOpyBAWlJ-Ux8v6@HlePp6+Utdng*FS@F+d@|ZhYBDf_dT1vn=Y)cZRcz@hOFysV$I*Zv8J;HsTTU){R=UVa{RV!=foDtZ?j$^QeROBW$gqJqOhZmVw4@MoE(g>syOgTMyyj|uqt4kir<d#yr=jR#&9l(8;LMaqqGn?j$_sYiSD{>KeqnDrF&dbp{`xnIGo@0=XF8nH5ahy)VF9KI?I2ki-8KXFQrPekUpIOc9)MrN1?@!I8rzE2Puhq)4H4n;G3VOqDuR!=S?gALW=WXoXYpGxt81Uk(Gn5)%X$!)cupLTziBh0auTod*T_+0Q(Q!GOgpJ%f#-9LwXP9>hCjU=8H$SGO=Jpws{diF94{6*NE>HX4&1psS==~yUQ;(**uHmHH68=yGd@#N(SnAapFVRR>cl~2L!4=2px^{O^KDox7e!e-`|ZOlk$8yXc@=HSy}8#eDtZ_$nn1|8iub6CC4JYGX`MI<743lj^*oC1($Eo3IUu`iW8Vsy}6bz@~Vf^-G|W#Kk9Tl&6m;~sQC(4zEu@}JmQkZdtDALBq8B$Lh(*I13zbpNe;GW-ur8ON=p7;w0PlKH75Uib_L%6>la0CWehgO%$v@Bm|b1X-h+%!Z1_KWb#fwCxsM>lf~hwlU*`s2%ikOL7hFLWLOSTG=h65Fyf>PmRKZ)?wL@-x$DfDk=a$h;T(Yfhdq^MKr-21y5u8mkZrAu9xMYuSAkX86Z_h)E^gMOy7WVo4**^i-k!yS'
COMPARE_B85 = 'c-pNyYjfL1lHc_!P`=s&aRzBhv2-zIT$MJ~*6vnv@kLJU2Nnx8B!(0s5WoVUW3H_Ke*Ksy07~)I=>rAK^z`)f^m_)cUcI{Ontam*Z7J&ZzUqQawXa2!w^ca{Zi0_DcXvVF2JNP*WfpW5yi|qg;JJ})S2Z#YN*I;Nx~PtOS$4CtvrqRDdOzp#cL3W|W!F?iA)8=-Xkj7==m9}-4Ayy>*@@T3PPRBh2gAjtJBT8<`=1}<v$i@k8<;2Giyc4+7$m>Q&7sSyGRQNSGw+VG;O<z$$S&Umd08Ji0BmGX%Fi%yBMT{78PrWxZD(h%UcEZY_jT2D0J8&fS{eTa3yy2i-52@#Y}-_OL)g{jRiL0ZqO8h%BZ|1Geoya3dmsPw^M_x5{Pix*a-gj{JNxPO)6IvQPdCY9Sj%Rgw=GcFruI3E!|XRv?y3|y1H`A@v6j#(4&A*A_jGpm!(VTIx=DZe`5$-5B-~WRVPCcY32Xxf;M0RV;y=LDc8$o(j^6I&<^dnJus!*%OaUrw4h4<q#JZ3vFal=ka%hUq?mpf8`N!Mz=Rg1b_J>b66G+5vCmRIEP1OI>O(S9B(zb(N+-mG-D%gioI*%#t?_PF{0Qir9(OJGFK}pk0t`EC3U7Q8*2SmfZ{BnRj+{@dhshUYx)$o%43uNcxvAf4TZUb1#I?rIQ@o7w0VTQ9zZUfkuR(2Eo7e4@_BA(~pf{*vd7Pl^7J_dEw<|ILTaSXD2y9GIcH&F&vk->8f@-3UsKt&4--HTap`z3E-fjfmzBVa)zrX#Qs?`u$sZC)yv22kWB2rfwWjF&FELsJHiMyQbJ<>F%X8vlQ{SOvf`TtbqVy$@so?1KJ?_y7+e?6l@5UOv+bJT5vhSxc0FSZrZ0;zq&>Wx0{5YPJmwP{IzAbhL_R>sTZVy9^m`xMF1X{kmDljY#^)odLaRY!A&LT3|Bh{xZx2Ob$v4v~R_s0GU}Oi8#^ToEp%KkBCiUpc`SwKnrCS5*_@~CUdnl|2*W4%n}qOM+>8`)Zpn$^!0IMMy+TiXhI9Bj95u>Y4Nye6JT$&Q0vzdzNZ-(D0-jhW|+c3m$vuf;_@ndiWM(|YW<tspf-T90~@Ktxed*<C`LG`Px``eANz^j^Z<C#vS)!|nx24Jwg|%42slJ<S;ZoRf1pk%TZz(4H5n^stQv*eXht?Tv~k8Zql26A(V{3Sa6qZZvRFTZ76OkF#5rZ`@H53%JB)dP5YYENanXc_Qhup{6UHh8(99a{F~vcI696)ch-nzZMLnW8iOM16eF8Ya<SGFP*hd<o)-71wQ)ti(`@{tQ9uT@}4bB}bcMl!gt|3`UX<jFVEGLR#(QABBi{{OMm(&=`<Z;q0=U^6==c{PZEH74U$xwViskNb7vC90RVPY`M@@rx+%yu9u;0dE70UjSD3$8rI{FawKowFQ#Tsw&(aAC^s4?KrwL2$Gp!y|Tlb=TG`zBsTM@&)_IB49sjm1l5Pk<~vVp~({Qj<O9r4NjaSj1)tx2|Y3?C^3pbYRJkeskQGXCThNYrcv$?FhU{mdal(#NemUq2x)N$Vi{<J5EqIr2l=lWbot6`1|0s83WTmaEt_$n3)G^p-Fi`2qdTDa10$F^=8O`ylavLr+(EQuSrxibg;Grp3f9Lo&nP5PVgaEIc&X$Oym6j|tA$G@#uC?R!Klg%3tB@jhy$GIp)Md|0Yd?Co<J`V{Ov<{t>)$tJhkpmIX+G)Oq%HUO_AeCvksuG0O#elO7svV=fJ}yJ*=)FmPO|TyPF{7GPDgCp8&<qU_%eK8yt>BJCqL~zsq?%Cjm}*>wuRNaJi9%B!<ZiY>(!eCD;)e@=pW?9K;t(9PrU_&$jx$+bEeJA4n<3WXTAZ4@BVu&Tq%BqU-emBGE44wJc#M2--@u!sF}YT)&*Jl8JeI4e7%S1uUgZ4BRSsgmu0Pqv%g6%jxSH^P5@e2nZ=E_c0OJ%TLal5j4muaz}g7ZSI}0o=33=VP=++k)F`6kzo=x?41>r$XeBls+G6kt~voq!HqFwM-j))^xl`vVYEz5BXMv~esnn8Yrb|O|AbI2ooq05dQ}(<G^4W`&|QG%AxB`Glrwfljp(BmXCq?gK!WT&Le_|>Sk)X;;CQ}8{Ut1o+`%leftc0FSWR=ftuR(N)TjE3s>4v!31=)=u+MjmU}q_6*f1G7(cSOpDIkS03v5rV&`EZ<$tt4D>PO6+z{+M4jT%1N6kw1q^;l-4mj&77o@?-&wRtOYu=tFBivfhd;Q0Vi_1;Bb0l7+oP&%SBK}EvWd%ZkWPXLX_5ShWmGhj}blF62=zh;%S|Ilx^{)C91g@%3$-RFauO0g89Loy92T=Y6IT6Fn5<Q74D%tk49@!-3i^lM)UP)2Q8>Y3ee5~unhRzib}Q8A(8nyBEQITNVp#lf_&=>!F!^#jleLm<{JvQx6)hL!k-hRgRZ3MA<*ap@4V!o>7YXIQICMHfDexu^O;?IP_9njm;y)(@*CM8>O=kupr9d4V+wdDJUcbVaVIFeSP-4*R#cg!OwX#aWQ_*w~StF&J<k$VkloFY(v+&mPSht3jh!Fme0~vJV%oR+S{iu-nQD11Q$S;j>x|P2|}yb3*c5xxsfERKo&HEdcir!?GkXeY`ks9_20Ajk*vUQ_kp8&vcAc9Kmh?m}ff1!TKo`kMhL1rz<?YlR}}eE35%x^>=;`iz|$y#2uxU)G!}{Jdrn;9(`VhqOQ|ItYrbLfL8{^v?t`8=`&KmD0{Yv5<G>d@ewr&QRw7dY8AdU{I>DW+DC&<nLvhT6KSVP4Ao!hm#V#%ktVazHOxWs0%2kHJjDx@2Ru)?R-hCM)ybnxL<!9Z)2*Uz@+=`TmJ@>UDN#+{M*4~@I5gH%7`N{DH}LSjiS)=_PJo1%(Yy}R@b&1NN%(^(K~*(eVBkK>W?i*XL3*^2$-;JrJT?kF>P85{u`n%;X5pxPwe24XfXV`hr?NwkzPj>==hT&_?WyYrvIU+4?w31Q5GE8ESc{R8ky7D;Vyzo9sM&nA`ah$3QNs|kQZNQ*1=F#E>eitHy;9`hZI>TA3|V8e(1{#CS&dwH$od{gld;4hVB~qB35i7<4ksg|+O>FD|D%>XH<nqnRRdG^LLs17W}c-7NXH6I)iVZd8oDQIYJlSER6XMWbr`{?Gx8hHAxxeUOE74guH|GbzR$5LeN<+}WS|Oo8M4j8;y5x-ITO_gl<e~k+Z9e9JXUWe4A<7w3paHRsH@_1K*9N++cZ228Sfn#8aDD?il!9>p7QB~R#SyH&fedAlv^%}kQnz*VEUE8Yg=%lsGc4j<8L^`o36_(qv5?eFM=%R?WGsmn~sY)`?IQZ=;V5{dWl0^T!FPLRRkJerZaW#B&okbAm{4RX!(o4maeZZRZc>yDso&?V`@syiYDsFc=i!8!H-p&fB6UvXveSv(9b{vfSJ?pR`H9VkWTMy_~3{(g+w}&9@~pjWk472j6^5`JIJUYuyxANx{{&sAxj7t%hJTGlVf$YV{GV{cxbXN|MS8~hcg58T+Pot`Ji?b5Bg6@i9=ChK)%v%Y)MfgMnz_H$y`LE(v(-%9a*9Qg|J=mWO=^$&Qz;u>J__9OOP7nyG_5aeTvUR6LOm678a%CWsKjlha=SDZeG1JyE!sDLcIH)i}fS4B_l}nZn71g_AA?N6-gQB&<{xqxf7cssAC8|4(n%NKj-uLMT(nHZt^0h;UpRmRLFf@f#2I4>1qT}3JFIe!ziA()f2*TewnrsX4s47L3Wg5rF1&#Il|GAS3FYGc?#n?*o!?n+-<(|$9im6UJi{ygPvJM@*t&-Js9+b^X>d1dw2f*CX-j$)p{e}N-@8X^S2xEy<A_43%R}mbAE|MJQ}PgdcoQnNwOMZC}gImiWs9LPvB(zeThRJL)S0Vy$XLj{i?S;Ic4#fj%iJQ5@SY2fT!jOLK(hU<Z*!r)A~B%`OT7fuwF7^gdIJU6j^8^XMk0N!P0zU%+<TWhEV4y8GM*<;yOj&uT6dEm!g6saebe!h~`jglq%%;x6L*EriBd60v=f_r#vhO>dAH7;yL)~qpoo{?)0f2DmX(YqrpKmjt3~!Cm8w+PhH6Hb<4ZLL{~wa0C}XCZ;!qjQMR0&x>vYXRNkj>5e@nx{N?uJ?G0V^nErBm^8xQ>Ns*;hSscT~xksnP*t4yax9el+C;!}w(?&~|-8yr^xlm6t;H%2ksk}B{#Y+fvApe&ook`-UZ-2#l-u|gyYS8PeFK?WaGj(FR7xnNE%^WetcrN8rueW<xVD#<+`I2QxQD=w{8`wQ<IgTK~GAEmT$)t*+LZgsGV@2BGsb*qs1{p`pD#eYFKCRX7akxDcMF55lG)NRveUZWP&Ode-C4eifYS9ohDI{D2p~t-JEr-gS)Md`~d771%Pg9~XB+5A|V$<xN<BrB>*ZibB#L|n^oKT3MSEC0&&UnQ{dxEQ)b^ACiDwMKCh91gcX!bm!CpX4bq`%=<*R{pHbv)wbg8qu1j9AdCe~#aq1JCn4<#|SJhV{N4HU3dBrYV<K%%8)4;!!$)bWfOL?qCOLZ0o4RV%-aC8WVzzay(e<Xi94MuY|Kw0^wt02W0-9i~H}@sW)Fz;eqo&pH(KwJYw00c6-dwTLE6yg}yxFGwnd^b`69poeYOJA6{}()8W+!_h`CzFCy+av;I{Fd-Kw_EW&S~#joulztE4m!=CU9`@*@<`q1Ll;Pwp`j^4mRfWdV1@7yCKss<&?QPM3DbDwdJW9Az)T#=>=2Iy!68cJr9y^anoRn_6O=~~4Qsv@RuVzIm6_vpk%^{k&u_n3q5jp6hDL|uSus<kvnBMifbRVjCcbOB~9Awj9J9AWA?ajoI8Xj*ekQr#7SasEX)rdy$Bd@XoaNDMaSx+xab=n~IF6%-j!j0a_f*sn7YpaWe@@Yj;TZ-x@SP=~ko>DvHp^4Ic2F2I-B6Q4q6fV$_tx~7Le&Hx@aNOlbym6_z_*%NCsi$1O)G}h3&<MG{v_hgG@6t75nH@(<|_-4%%l9@$%_YmtaTA>LOGcA{s`}$7fmm%Kc4C(sWV^{#DhDwe*SxUUTo~f9aaB1Kq@y4PDZx3}%vJlu?bpaKb!Q}l*_)c8Mc8pWqmru1y53Cqcj~ACbd!q*HaGGP^IWyEv<?x7uPM8%_-4cv<Mdsv*qn8j(Pu`xv3$*w-MuYipUgz|&!;_Jj=O;LS=b9^XG0G@{FAL*W>6mZP^>{C56yEUU<!es_uf8PE7vukbJ}mGLEAT^-Lksx|eq|J5NDnCuyz0t#sy;EYUN9xXv0$U<p_C?ei}{NaM*^`IC+IGctp&#+O3((C(m|jT;qCrrC%b2d_neqBx<`rPELc5N7+CnccT3Uf2=v_j04V*Ot30s99)GGauvBxMzIJIK%Z3$fWaby$^yft}f58&?DY?2QPQq~w?k(6A)f)6rRc7pXyc@a^W!R(3=rh<zjv#PRt=L1ToC-*Cx0seL{<|tAMHZ=!Eci$Y<pF%UOew@@(?h8he(|X}$lhdD9K*%MJk}euczbo}#M&INhl{KExxKR(F7#6mCs@Ypz<Ig-5-tUHf~7z*{vsgPiz!jrLl+&UZB(-Ed>{vCKz6Zy83z_+(D3I`Z*bx_zy3{?R`L3s+8_)l+o0|8qOh6V(;0qql~NrgO_L-{Q@qBXrXjlw`tGes^cQfmn`U=FvOiM$B)VpR8Tc;P1MZuItQ6siUXuA!oqa>`GTgK1jGmtYPzPD3x=C73b*f?<bVFO4C>Z*OP@u-dL)PhJ>D)p!r#yJL12#f*T{FQU7$`;2j4Cmm{L)QeiB*=DyCghx+v)eymhRfBi%V1&(%g;}W8)zY;{m&3hcmHZLaf#s+oi2kgb8{{m!M|ZVPCfseQNt3ytpWq;OD^zi*}Re2}yDko&7KWQD+M'


def _core(encoded, expected):
    raw = zlib.decompress(base64.b85decode(encoded.encode("ascii")))
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("embedded frozen core hash mismatch")
    return raw


def _replacement(source):
    return ast.parse(source).body


def adapt_snapshot_tree(raw):
    """Change only snapshot connection setup and expected database identity."""
    tree = ast.parse(raw.decode("utf-8"))
    target = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "snapshot")
    old_start = target.body[:3]
    if [ast.unparse(x) for x in old_start] != [
        "host = host or os.environ.get('DB_HOST', '')",
        "db_name = os.environ.get('DB_NAME', db_name)",
        "guard_connection(host, db_name)",
    ]:
        raise ValueError("snapshot connection AST drift")
    target.body[:3] = _replacement("""
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.prod')
import MySQLdb
import MySQLdb.cursors
from django.db import connection as configured
db_name = configured.settings_dict['NAME']
expected_db_hash = os.environ.get('V656_EXPECTED_DATABASE_NAME_SHA256', '')
if not isinstance(db_name, str) or hashlib.sha256(db_name.encode('utf-8')).hexdigest() != expected_db_hash:
    raise RuntimeError('configured production database identity hash mismatch')
""")
    connects = [n for n in ast.walk(target) if isinstance(n, ast.Assign) and ast.unparse(n) ==
                "conn = MySQLdb.connect(unix_socket=host, user='root', passwd='', db=db_name, charset='utf8mb4')"]
    if len(connects) != 1:
        raise ValueError("snapshot direct connection AST drift")
    index = target.body.index(connects[0])
    target.body[index:index + 1] = _replacement("configured.ensure_connection()\nconn = configured.connection")
    candidates = [n for n in ast.walk(target) if isinstance(n, ast.If) and ast.unparse(n.test) == "actual_db != 'rehearsal'"]
    if len(candidates) != 1 or len(candidates[0].body) != 1 or ast.unparse(candidates[0].body[0]) != "raise RuntimeError('connected database identity is not rehearsal')":
        raise ValueError("snapshot identity guard AST drift")
    node = candidates[0]
    node.test = ast.parse("actual_db != db_name", mode="eval").body
    node.body = _replacement("raise RuntimeError('connected database identity differs from configured production DB')")
    return ast.fix_missing_locations(tree)


def adapt_snapshot(raw):
    return compile(adapt_snapshot_tree(raw), "<v656-frozen-snapshot-adapted>", "exec")


def run_snapshot(argv=None):
    raw = _core(SNAPSHOT_B85, SNAPSHOT_SHA256)
    namespace = {"__name__": "__main__", "__file__": "<v656-frozen-snapshot>"}
    sys.argv = ["snapshot656.py", *(sys.argv[1:] if argv is None else argv)]
    exec(adapt_snapshot(raw), namespace, namespace)


def normalize_production_snapshots(before, after, expected_db_hash):
    """Copy snapshots and normalize only identity/schema-qualifier provenance."""
    for snapshot in (before, after):
        db = snapshot.get("database")
        if not isinstance(db, str) or hashlib.sha256(db.encode("utf-8")).hexdigest() != expected_db_hash:
            raise ValueError("raw production database identity mismatch")
    left, right = copy.deepcopy(before), copy.deepcopy(after)
    for snapshot in (left, right):
        snapshot["database"] = "rehearsal"
        rows = snapshot.get("schema", {}).get("foreign_key_rules", [])
        for row in rows:
            if len(row) > 3 and row[3] == before["database"]:
                row[3] = "rehearsal"
    return left, right


def compare_snapshots(paths, expected_db_hash):
    if len(paths) != 8:
        raise ValueError("exactly eight comparison inputs required")
    raw = [pathlib.Path(p).read_bytes() for p in paths]
    values = [json.loads(v) for v in raw]
    before, after = normalize_production_snapshots(values[0], values[1], expected_db_hash)
    normalized = [before, after, *values[2:]]
    core = _core(COMPARE_B85, COMPARE_SHA256)
    namespace = {"__name__": "v656_frozen_compare", "__file__": "<v656-frozen-compare>"}
    # The frozen comparator imports canonical helpers from snapshot656. Supply
    # only the pinned original module; never resolve a host/PYTHONPATH lookalike.
    helpers = types.ModuleType('snapshot656')
    exec(compile(_core(SNAPSHOT_B85, SNAPSHOT_SHA256), '<v656-pinned-canonical-helpers>', 'exec'), helpers.__dict__)
    previous = sys.modules.get('snapshot656')
    sys.modules['snapshot656'] = helpers
    try:exec(compile(core, "<v656-frozen-compare>", "exec"), namespace, namespace)
    finally:
        if previous is None:sys.modules.pop('snapshot656', None)
        else:sys.modules['snapshot656'] = previous
    result = namespace["compare"](*normalized)
    result["production_identity_normalization"] = {
        "contract": "only snapshot.database and schema.foreign_key_rules[*][3] identity qualifier normalized to rehearsal",
        "expected_database_name_sha256": expected_db_hash,
        "raw_input_sha256": [hashlib.sha256(v).hexdigest() for v in raw],
    }
    return result


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--output", required=True)
    snap.add_argument("--projection-before")
    snap.add_argument("--column-probes")
    comp = sub.add_parser("compare")
    comp.add_argument("inputs", nargs=8)
    comp.add_argument("--expected-db-name-sha256", required=True)
    args = parser.parse_args()
    if args.command == "snapshot":
        forwarded = ["--output", args.output]
        if args.projection_before:
            forwarded += ["--projection-before", args.projection_before]
        if args.column_probes:
            forwarded += ["--column-probes", args.column_probes]
        run_snapshot(forwarded)
    else:
        if len(args.expected_db_name_sha256) != 64 or any(c not in "0123456789abcdef" for c in args.expected_db_name_sha256):
            raise ValueError("expected database name SHA256 required")
        print(json.dumps(compare_snapshots(args.inputs, args.expected_db_name_sha256), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()

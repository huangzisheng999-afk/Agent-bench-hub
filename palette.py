"""Constant OKLab lightness ladder; climate is a small vector, not a replacement theme."""
from math import cos, sin, radians

HUES = dict(spring=143, summer=188, autumn=71, winter=240)
SKY = {'clear-day': (87, '#bd941e'), 'cloudy': (245, '#768a96'), 'rainy': (213, '#447895'),
       'foggy': (67, '#c59845'), 'thunderstorm': (174, '#476d70'), 'snowy': (258, '#638bab')}

def lab(L, a, b):
    l = (L + .3963377774*a + .2158037573*b)**3
    m = (L - .1055613458*a - .0638541728*b)**3
    s = (L - .0894841775*a - 1.291485548*b)**3
    def byte(x):
        v = 12.92*x if x <= .0031308 else 1.055*x**(1/2.4)-.055
        return f'{round(255*max(0,min(1,v))):02x}'
    return '#' + ''.join(map(byte, (4.0767416621*l-3.3077115913*m+.2309699292*s,
                                   -1.2684380046*l+2.6097574011*m-.3413193965*s,
                                   -.0041960863*l-.7034186147*m+1.707614701*s)))

def palette(season, weather):
    h, w = radians(HUES[season]), radians(SKY[weather][0])
    def tone(L, C, shift=.0035):
        return lab(L, C*cos(h)+shift*cos(w), C*sin(h)+shift*sin(w))
    paper, canvas, tint = tone(.991,.004,.002), tone(.968,.012), tone(.943,.02)
    soft, line, rail = tone(.914,.032), tone(.869,.024), tone(.82,.041)
    pigment, accent, deep = tone(.514,.078), tone(.39,.062), tone(.308,.045)
    ink, muted, faint = tone(.245,.02), tone(.384,.022), tone(.465,.022)
    warning, amber, error, rose = '#983a10','#fbe7d7','#943629','#f9e5df'
    green, leaf = '#316240','#e4efe4'
    return dict(bg=canvas,surface=paper,surfaceAlt=tint,sidebar=tint,raised=paper,
        border=line,borderStrong=rail,divider=line,ink=ink,muted=muted,faint=faint,
        primary=soft,primaryStrong=deep,primaryHover=line,primaryActive=rail,
        primarySoft=tint,primarySubtle=canvas,onAccent=deep,navActive=soft,
        navActiveBorder=soft,navHover=canvas,sourceSurface=canvas,sourceChip=paper,
        sourceChipHover=tint,sourceChipSelected=soft,sourceChipSelectedHover=line,
        sourceChipPressed=rail,sourceChipBorder=line,sourceSelectionBorder=rail,
        sourceSelectionInk=deep,sourceFocus=accent,sourceCountSurface=tint,sourceCountSelected=paper,
        chipSuccessBg=leaf,chipWarningBg=amber,chipErrorBg=rose,chipInfoBg=tint,
        success=green,successWash=leaf,warning=warning,warningWash=amber,error=error,errorWash=rose,
        cyan=pigment,accent=pigment,accentText=accent,accentSoft=soft,accentWash=tint,track=line,
        tableHead=tint,selected=soft,shadow=ink,gaugePrimary=pigment,gaugeSecondary=accent,
        gaugeCost=pigment,gaugePeak=accent,gauge=dict(track=line,track_rim=paper,
            tick_major=muted,tick_minor=tone(.71,.03),needle=deep,hub=accent,hub_core=paper),
        sky=SKY[weather][1],white='#ffffff',dangerPressed='#742719',
        fx=dict(sun='#d1a320',sunCore='#fff4b2',mist='#ffd676',lamp='#633b0c',
            cloud=tone(.93,.016,.008),cloudLine=tone(.57,.029,.018),rain='#37799a',
            ice='#749ab2',frost='#f5fbff',bolt='#c9a649',core='#fff8d5'))

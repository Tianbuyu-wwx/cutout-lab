// Integer half-up rounding, shared with the local service in grid_tiles.py.
const GridGeometry=(()=>{
  function axis(a,b,count,limit){
    if(!Number.isInteger(count)||count<2||count>12)throw Error('行数和列数均为 2 至 12 的整数。');
    if(![...a,...b,limit].every(Number.isInteger)||a[0]<0||a[1]<=a[0]||b[1]<=b[0]||
       a[1]>b[0]||b[1]>limit||limit>8192)throw Error('请按左上、右下的顺序框选完整格子。');
    const p=a[1]-a[0],q=b[1]-b[0],steps=count-1;
    if(Math.min(p,q)<20||Math.max(p,q)>1024||Math.abs(p-q)*10>Math.max(p,q))
      throw Error('两个角格尺寸应接近，边长须在 20 至 1024 像素之间。');
    const size=Math.floor((p+q+1)/2),span=b[0]+b[1]-a[0]-a[1];
    if(span<2*size*steps||span>3.5*size*steps)throw Error('格子重叠或间距过大，请核对行列数和边框。');
    const starts=Array.from({length:count},(_,i)=>Math.floor(((a[0]+a[1]-size)*steps+span*i+steps)/(2*steps)));
    if(starts[0]<0||starts[count-1]+size>limit)throw Error('网格超出原图，请调整框选。');
    return {starts,size};
  }
  function boxes({first:a,last:b,cols,rows,width,height}){
    if(![a,b].every(r=>Array.isArray(r)&&r.length===4))throw Error('请先框出左上和右下两个完整格子。');
    const x=axis([a[0],a[2]],[b[0],b[2]],cols,width),y=axis([a[1],a[3]],[b[1],b[3]],rows,height);
    const w=x.size,h=y.size;
    if(cols*rows>120||Math.max(w,h)*3>Math.min(w,h)*4||width*height>24000000)
      throw Error('仅支持规则近方格，最多 120 格、2400 万像素。');
    return y.starts.flatMap(top=>x.starts.map(left=>[left,top,w,h]));
  }
  function rect(a,b){
    return [Math.min(a.x,b.x),Math.min(a.y,b.y),Math.max(a.x,b.x),Math.max(a.y,b.y)];
  }
  function point(x,y,box,width,height){
    return {x:Math.max(0,Math.min(width,Math.round((x-box.left)*width/box.width))),
            y:Math.max(0,Math.min(height,Math.round((y-box.top)*height/box.height)))};
  }
  return {boxes,rect,point};
})();
if(typeof module!=='undefined')module.exports=GridGeometry;

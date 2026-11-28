import com.intellij.openapi.Disposable;
import com.intellij.openapi.util.Disposer;
import com.intellij.psi.PsiErrorElement;
import com.intellij.psi.util.PsiTreeUtil;
import org.jetbrains.kotlin.cli.jvm.compiler.EnvironmentConfigFiles;
import org.jetbrains.kotlin.cli.jvm.compiler.KotlinCoreEnvironment;
import org.jetbrains.kotlin.config.CompilerConfiguration;
import org.jetbrains.kotlin.psi.*;
import java.nio.file.*;
import java.util.*;
public final class EGKotlinProbe {
  static int line(int[] starts, int offset) {int n=Arrays.binarySearch(starts, offset);return n>=0?n+1:-n-1;}
  public static void main(String[] args) throws Exception {
    if(args.length<1||args.length>16)throw new IllegalArgumentException("file count");
    Disposable disposable=Disposer.newDisposable();
    try {
      var env=KotlinCoreEnvironment.createForProduction(disposable,new CompilerConfiguration(),EnvironmentConfigFiles.JVM_CONFIG_FILES);
      var factory=new KtPsiFactory(env.getProject(),false);
      for(String arg:args){
        Path file=Path.of(arg);long size=Files.size(file);if(size<1||size>2*1024*1024)throw new IllegalArgumentException("file size");
        String text=Files.readString(file);var psi=factory.createFile(file.getFileName().toString(),text);
        var errors=PsiTreeUtil.collectElementsOfType(psi,PsiErrorElement.class);
        var defs=PsiTreeUtil.collectElementsOfType(psi,KtNamedDeclaration.class).stream().filter(x->x instanceof KtNamedFunction||x instanceof KtClassOrObject).toList();
        int[] starts=java.util.stream.IntStream.concat(java.util.stream.IntStream.of(0),java.util.stream.IntStream.range(0,text.length()).filter(i->text.charAt(i)=='\n').map(i->i+1)).toArray();
        System.out.println("FILE\t"+file.getFileName()+"\t"+errors.size()+"\t"+defs.size());
        for(var e:errors.stream().limit(32).toList())System.out.println("ERROR\t"+line(starts,e.getTextOffset())+"\t"+e.getTextOffset());
        for(var d:defs.stream().limit(2048).toList()){
          String name=d.getName();if(name==null||!name.matches("[A-Za-z_][A-Za-z0-9_]{0,127}"))continue;
          var r=d.getTextRange();System.out.println("DEF\t"+name+"\t"+line(starts,r.getStartOffset())+"\t"+line(starts,Math.max(r.getStartOffset(),r.getEndOffset()-1)));
        }
      }
    }finally{Disposer.dispose(disposable);}
  }
}
